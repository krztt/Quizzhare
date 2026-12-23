import os
from pathlib import Path
from typing import Any
import threading

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH_BYTES = 2  # int16
MIN_RECORD_BYTES = int(SAMPLE_RATE * SAMPLE_WIDTH_BYTES * 0.4)  # ~0.4 s
MAX_RECORD_SECONDS = 300  # auto-stop after 5 minutes
MAX_RECORD_BYTES = int(SAMPLE_RATE * SAMPLE_WIDTH_BYTES * MAX_RECORD_SECONDS)
REQUIRED_MODEL_FILES = ("model.bin", "config.json", "tokenizer.json")
VOCAB_MODEL_FILES = ("vocabulary.txt", "vocabulary.json")

DEFAULT_MODEL_NAME = os.environ.get("QUIZZHARE_WHISPER_MODEL", "").strip() or "small"
MODELS_DIR = Path(__file__).parent.parent / "assets" / "models" / "whisper"

_models: dict[tuple[str, str | None], Any] = {}
_model_lock = threading.Lock()
_transcribe_lock = threading.Lock()
_import_hint_cache: dict[str, str] = {}


def _model_dir_complete(model_dir: Path) -> bool:
	"""Return True if model_dir holds a full Whisper model, not a partial download."""
	if not model_dir.is_dir():
		return False
	for name in REQUIRED_MODEL_FILES:
		if not (model_dir / name).is_file():
			return False
	return any((model_dir / name).is_file() for name in VOCAB_MODEL_FILES)


def _has_complete_snapshot(snapshots: Path) -> bool:
	if not snapshots.is_dir():
		return False
	return any(_model_dir_complete(child) for child in snapshots.iterdir() if child.is_dir())


def _resolve_model_source(model_name: str = DEFAULT_MODEL_NAME) -> tuple[str | None, str | None]:
	"""Return (model_path_or_id, download_root) if cached locally, else (None, None)."""
	override = os.environ.get("QUIZZHARE_WHISPER_MODEL_PATH", "").strip()
	if override:
		override_path = Path(override)
		if _model_dir_complete(override_path):
			return str(override_path), None

	direct_dir = MODELS_DIR / model_name
	if _model_dir_complete(direct_dir):
		return str(direct_dir), None

	repo_slug = f"models--Systran--faster-whisper-{model_name}"

	# Check Hugging Face cache layout under assets/models/whisper.
	if MODELS_DIR.exists():
		snapshots = MODELS_DIR / repo_slug / "snapshots"
		if _has_complete_snapshot(snapshots):
			return model_name, str(MODELS_DIR)

	# Check default Hugging Face user cache if present.
	hf_home_env = os.environ.get("HF_HOME", "").strip()
	hf_home = (
		Path(hf_home_env) / "hub"
		if hf_home_env
		else Path.home() / ".cache" / "huggingface" / "hub"
	)
	snapshots = hf_home / repo_slug / "snapshots"
	if _has_complete_snapshot(snapshots):
		return model_name, None

	return None, None


def _import_hint(module_name: str, missing_hint: str) -> str:
	if module_name in _import_hint_cache:
		return _import_hint_cache[module_name]
	try:
		__import__(module_name)
	except ImportError:
		_import_hint_cache[module_name] = missing_hint
	else:
		_import_hint_cache[module_name] = ""
	return _import_hint_cache[module_name]


def voice_availability(model_name: str = DEFAULT_MODEL_NAME) -> tuple[bool, str]:
	"""Return (ready, user_facing_hint) without touching the network."""
	hint = _import_hint("sounddevice", "Offline mic unavailable: run `pip install sounddevice` (or press Win+H to dictate).")
	if hint:
		return False, hint

	hint = _import_hint("faster_whisper", "Offline STT unavailable: run `pip install faster-whisper` (or press Win+H to dictate).")
	if hint:
		return False, hint

	source, _ = _resolve_model_source(model_name)
	if source is None:
		return (
			False,
			f"Offline Whisper model '{model_name}' not cached yet — download it once into assets/models/whisper (or press Win+H).",
		)
	return True, f"Offline voice ready (Whisper {model_name}, mixed English/Tagalog)."


def _get_whisper_model(model_name: str = DEFAULT_MODEL_NAME):
	source, download_root = _resolve_model_source(model_name)
	if source is None:
		raise RuntimeError(f"Offline Whisper model '{model_name}' is not downloaded yet.")
	cache_key = (source, download_root)
	with _model_lock:
		model = _models.get(cache_key)
		if model is not None:
			return model
		from faster_whisper import WhisperModel

		kwargs = {
			"device": "cpu",
			"compute_type": "int8",
			"local_files_only": True,
		}
		if download_root is not None:
			kwargs["download_root"] = download_root
		model = WhisperModel(source, **kwargs)
		_models[cache_key] = model
		return model


class OfflineVoiceRecorder:
	def __init__(self, model_name: str = DEFAULT_MODEL_NAME):
		self.model_name = model_name
		self._lock = threading.Lock()
		self._stream_lock = threading.Lock()
		self._stream = None
		self._chunks: list[bytes] = []
		self._recording = False
		self._total_bytes = 0
		self.limit_reached = False

	@property
	def is_recording(self) -> bool:
		with self._lock:
			return self._recording

	def _on_audio(self, indata, frames, time_info, status):
		data = bytes(indata)
		reached_limit = False
		with self._lock:
			if not self._recording:
				return
			remaining = MAX_RECORD_BYTES - self._total_bytes
			if remaining <= 0:
				self.limit_reached = True
				reached_limit = True
			else:
				if len(data) > remaining:
					data = data[:remaining]
					self.limit_reached = True
					reached_limit = True
				self._chunks.append(data)
				self._total_bytes += len(data)
		if reached_limit:
			threading.Thread(target=self._auto_stop, daemon=True).start()

	def _auto_stop(self) -> None:
		"""Stop capture after the recording cap is hit, without blocking the audio callback."""
		try:
			with self._stream_lock:
				with self._lock:
					self._recording = False
					stream = self._stream
					self._stream = None
				if stream is not None:
					try:
						stream.stop()
					except Exception:
						pass
					try:
						stream.close()
					except Exception:
						pass
		except Exception:
			pass

	def start(self) -> tuple[bool, str]:
		ok, hint = voice_availability(self.model_name)
		if not ok:
			return False, hint
		with self._stream_lock:
			with self._lock:
				if self._recording:
					return True, "Already recording."
				self._chunks = []
				self._total_bytes = 0
				self.limit_reached = False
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
		with self._stream_lock:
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
		with _transcribe_lock:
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
