"""Share a .qshare package with a nearby peer over the local network.

No internet or account is needed. The sender runs a small read-only HTTP
server for one package while the share dialog stays open. The receiver opens
Import, pastes the share link, and the app downloads and imports the package.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request

from components.peer_share import SHARE_EXT, ShareError, read_share_manifest
from file_handler import sanitize_filename, unique_file_path

MAX_SHARE_BYTES = 250 * 1024 * 1024
DOWNLOAD_CHUNK = 65536


def local_ip() -> str:
	"""Best-effort local IPv4 address for this computer on the current network."""
	sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
	try:
		sock.connect(("10.255.255.255", 1))
		address = sock.getsockname()[0]
		if address and not address.startswith("127."):
			return address
	except OSError:
		pass
	finally:
		sock.close()
	try:
		address = socket.gethostbyname(socket.gethostname())
		if address and not address.startswith("127."):
			return address
	except OSError:
		pass
	return "127.0.0.1"


class _ShareHandler(BaseHTTPRequestHandler):
	server_version = "QuizzhareShare/1.0"

	def log_message(self, format, *args):
		return

	def _send_text(self, code: int, message: str) -> None:
		data = message.encode("utf-8")
		self.send_response(code)
		self.send_header("Content-Type", "text/plain; charset=utf-8")
		self.send_header("Content-Length", str(len(data)))
		self.end_headers()
		self.wfile.write(data)

	def do_GET(self):
		owner = getattr(self.server, "share_owner", None)
		path = urllib.parse.urlsplit(self.path).path.strip("/")
		if owner is None or path != owner.token:
			self._send_text(404, "Share link is not active.")
			return
		try:
			data = owner.share_path.read_bytes()
		except OSError:
			self._send_text(500, "Share file could not be read.")
			return
		self.send_response(200)
		self.send_header("Content-Type", "application/zip")
		self.send_header("Content-Length", str(len(data)))
		self.send_header("Content-Disposition", f'attachment; filename="{owner.download_name}"')
		self.end_headers()
		self.wfile.write(data)


class ShareServer:
	"""Temporary local HTTP server that serves one share file to peers."""

	def __init__(
		self,
		share_path: str | Path,
		*,
		bind_host: str = "0.0.0.0",
		port: int = 0,
		advertise_host: str | None = None,
	):
		path = Path(share_path)
		if not path.is_file():
			raise ShareError("Share file was not found.")
		self.share_path = path
		self.token = secrets.token_hex(4)
		name = sanitize_filename(path.name, "shared")
		self.download_name = name if name.lower().endswith(SHARE_EXT) else name + SHARE_EXT
		self.advertise_host = advertise_host
		try:
			self._server = ThreadingHTTPServer((bind_host, port), _ShareHandler)
		except OSError as error:
			raise ShareError(f"Could not start local sharing: {error}") from error
		self._server.daemon_threads = True
		self._server.share_owner = self
		self.port = int(self._server.server_address[1])
		self._thread: threading.Thread | None = None
		self._stopped = False

	@property
	def link(self) -> str:
		host = self.advertise_host or local_ip()
		if ":" in host and not host.startswith("["):
			host = f"[{host}]"
		return f"http://{host}:{self.port}/{self.token}"

	def start(self) -> "ShareServer":
		if self._thread is None and not self._stopped:
			self._thread = threading.Thread(
				target=self._server.serve_forever,
				kwargs={"poll_interval": 0.1},
				daemon=True,
			)
			self._thread.start()
		return self

	def stop(self) -> None:
		if self._stopped:
			return
		self._stopped = True
		try:
			self._server.shutdown()
		except Exception:
			pass
		try:
			self._server.server_close()
		except Exception:
			pass
		thread = self._thread
		if thread is not None and thread.is_alive() and thread is not threading.current_thread():
			thread.join(timeout=2)

	def __enter__(self) -> "ShareServer":
		return self.start()

	def __exit__(self, *_):
		self.stop()


def normalize_share_link(raw: str) -> str:
	text = (raw or "").strip().strip('"').strip("'")
	if not text:
		raise ShareError("Enter a share link.")
	if "://" not in text:
		text = "http://" + text
	parts = urllib.parse.urlsplit(text)
	if parts.scheme.lower() != "http":
		raise ShareError("Share links must start with http://.")
	token = parts.path.strip("/")
	if not parts.hostname or not token or "/" in token:
		raise ShareError("Enter a full share link, like http://192.168.1.20:50000/a1b2c3d4.")
	try:
		port = parts.port
	except ValueError as error:
		raise ShareError("The share link has an invalid port.") from error
	host = parts.hostname
	if ":" in host and not host.startswith("["):
		host = f"[{host}]"
	netloc = host if port is None else f"{host}:{port}"
	return f"http://{netloc}/{token}"


def download_share_file(
	link: str,
	dest_dir: str | Path,
	*,
	timeout: float = 10,
	max_bytes: int = MAX_SHARE_BYTES,
) -> Path:
	"""Download a shared package from a peer link and validate it."""
	url = normalize_share_link(link)
	request = urllib.request.Request(url, headers={"User-Agent": "Quizzhare/1.0"})
	try:
		with urllib.request.urlopen(request, timeout=timeout) as response:
			length = str(response.headers.get("Content-Length") or "").strip()
			if length.isdigit() and int(length) > max_bytes:
				raise ShareError("This share file is too large.")
			chunks: list[bytes] = []
			total = 0
			while True:
				chunk = response.read(DOWNLOAD_CHUNK)
				if not chunk:
					break
				total += len(chunk)
				if total > max_bytes:
					raise ShareError("This share file is too large.")
				chunks.append(chunk)
			data = b"".join(chunks)
	except ShareError:
		raise
	except urllib.error.HTTPError as error:
		if error.code == 404:
			raise ShareError("This share link is not active. Ask the sender to start sharing again.") from error
		raise ShareError(f"The sender could not send this file (HTTP {error.code}).") from error
	except (urllib.error.URLError, TimeoutError, OSError) as error:
		raise ShareError("Could not reach the sender. Make sure both devices use the same Wi-Fi or hotspot.") from error
	if not data:
		raise ShareError("The sender returned an empty file.")

	root = Path(dest_dir)
	root.mkdir(parents=True, exist_ok=True)
	token = urllib.parse.urlsplit(url).path.strip("/") or "share"
	dest = unique_file_path(root, f"shared_{token}", SHARE_EXT, fallback="shared")
	try:
		dest.write_bytes(data)
		read_share_manifest(dest)
	except Exception:
		try:
			dest.unlink(missing_ok=True)
		except OSError:
			pass
		raise
	return dest
