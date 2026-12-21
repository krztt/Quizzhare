import os
from pathlib import Path
import tempfile
import threading
import wave

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH_BYTES = 2  # int16
MIN_RECORD_BYTES = int(SAMPLE_RATE * SAMPLE_WIDTH_BYTES * 0.4)  # ~0.4 s

DEFAULT_MODEL_NAME = os.environ.get("QUIZZHARE_WHISPER_MODEL", "small")
MODELS_DIR = Path(__file__).parent.parent / "assets" / "models" / "whisper"

_model = None
_model_lock = threading.Lock()


def _resolve_model_source(model_name: str = DEFAULT_MODEL_NAME) -> tuple[str | None, str | None]:
	"""Return (model_path_or_id, download_root) if cached locally, else (None, None)."""
	override = os.environ.get("QUIZZHARE_WHISPER_MODEL_PATH", "").strip()
	if override:
		override_path = Path(override)
		if (override_path / "model.bin").exists():
			return str(override_path), None

	direct_dir = MODELS_DIR / model_name
	if (direct_dir / "model.bin").exists():
		return str(direct_dir), None

	# Check Hugging Face cache layout under assets/models/whisper.
	if MODELS_DIR.exists():
		repo_slug = f"models--Systran--faster-whisper-{model_name}"
		if (MODELS_DIR / repo_slug / "snapshots").exists():
			return model_name, str(MODELS_DIR)

	# Check default Hugging Face user cache if present.
	hf_home = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"
	repo_slug = f"models--Systran--faster-whisper-{model_name}"
	if (hf_home / repo_slug / "snapshots").exists():
		return model_name, None

	return None, None


def voice_availability(model_name: str = DEFAULT_MODEL_NAME) -> tuple[bool, str]:
	"""Return (ready, user_facing_hint) without touching the network."""
	try:
		import sounddevice  # noqa: F401
	except ImportError:
		return False, "Offline mic unavailable: run `pip install sounddevice` (or press Win+H to dictate)."

	try:
		import faster_whisper  # noqa: F401
	except ImportError:
		return False, "Offline STT unavailable: run `pip install faster-whisper` (or press Win+H to dictate)."

	source, _ = _resolve_model_source(model_name)
	if source is None:
		return (
			False,
			f"Offline Whisper model '{model_name}' not cached yet — download it once into assets/models/whisper (or press Win+H).",
		)
	return True, f"Offline voice ready (Whisper {model_name}, mixed English/Tagalog)."


def _get_whisper_model(model_name: str = DEFAULT_MODEL_NAME):
	global _model
	with _model_lock:
		if _model is not None:
			return _model
		from faster_whisper import WhisperModel

		source, download_root = _resolve_model_source(model_name)
		if source is None:
			raise RuntimeError(f"Offline Whisper model '{model_name}' is not downloaded yet.")

		kwargs = {
			"device": "cpu",
			"compute_type": "int8",
			"local_files_only": True,
		}
		if download_root is not None:
			kwargs["download_root"] = download_root
		_model = WhisperModel(source, **kwargs)
		return _model


class OfflineVoiceRecorder:
	def __init__(self, model_name: str = DEFAULT_MODEL_NAME):
		self.model_name = model_name
		self._lock = threading.Lock()
		self._stream = None
		self._chunks: list[bytes] = []
		self._recording = False

	@property
	def is_recording(self) -> bool:
		with self._lock:
			return self._recording

	def _on_audio(self, indata, frames, time_info, status):
		data = bytes(indata)
		with self._lock:
			if self._recording:
				self._chunks.append(data)

	def start(self) -> tuple[bool, str]:
		ok, hint = voice_availability(self.model_name)
		if not ok:
			return False, hint
		with self._lock:
			if self._recording:
				return True, "Already recording."
			self._chunks = []
		try:
			import sounddevice as sd

			stream = sd.RawInputStream(
				samplerate=SAMPLE_RATE,
				channels=CHANNELS,
				dtype="int16",
				callback=self._on_audio,
			)
			stream.start()
		except Exception as error:
			return False, f"Could not open microphone: {error}"

		with self._lock:
			self._stream = stream
			self._recording = True
		return True, "Recording offline... click Stop & transcribe when finished."

	def _drain_stream(self) -> bytes:
		with self._lock:
			self._recording = False
			stream = self._stream
			self._stream = None
			chunks = self._chunks
			self._chunks = []
		if stream is not None:
			try:
				stream.stop()
			except Exception:
				pass
			try:
				stream.close()
			except Exception:
				pass
		return b"".join(chunks)

	def cancel(self) -> None:
		self._drain_stream()

	def stop_and_transcribe(
		self,
		prompt_hint: str = "",
		language: str = "auto",
	) -> tuple[str, str]:
		"""Stop capture and transcribe in-memory audio via local Whisper.

		Returns (transcript_text, detected_language_code).
		"""
		raw_audio = self._drain_stream()
		if len(raw_audio) < MIN_RECORD_BYTES:
			return "", ""

		import numpy as np

		even_len = len(raw_audio) - (len(raw_audio) % SAMPLE_WIDTH_BYTES)
		audio = np.frombuffer(raw_audio[:even_len], dtype=np.int16).astype(np.float32) / 32768.0
		model = _get_whisper_model(self.model_name)
		lang_arg = None if (not language or language == "auto") else language
		segments, info = model.transcribe(
			audio,
			language=lang_arg,
			initial_prompt=prompt_hint or None,
			vad_filter=True,
			condition_on_previous_text=False,
		)
		text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
		detected = getattr(info, "language", "") or ""
		return text, detected