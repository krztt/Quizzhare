from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import pytest

from components import lan_share
from components.peer_share import ShareError, create_share_file, read_share_manifest


def _make_share(tmp_path):
	doc = tmp_path / "Cells.revx"
	doc.write_bytes(b"reviewer bytes")
	share = tmp_path / "Cells.qshare"
	create_share_file(share, [
		{"title": "Cells", "material_type": "reviewer", "file_path": str(doc), "course_name": "Biology"},
	])
	return share


def test_normalize_share_link_accepts_full_and_short_forms():
	expected = "http://192.168.1.20:50000/a1b2c3d4"
	assert lan_share.normalize_share_link(expected) == expected
	assert lan_share.normalize_share_link(" 192.168.1.20:50000/a1b2c3d4 ") == expected
	assert lan_share.normalize_share_link("http://192.168.1.20:50000/a1b2c3d4/") == expected
	with pytest.raises(ShareError):
		lan_share.normalize_share_link("")
	with pytest.raises(ShareError):
		lan_share.normalize_share_link("https://192.168.1.20:50000/a1b2c3d4")
	with pytest.raises(ShareError):
		lan_share.normalize_share_link("192.168.1.20:bad/a1b2c3d4")
	with pytest.raises(ShareError):
		lan_share.normalize_share_link("192.168.1.20:50000")


def test_share_server_serves_file_and_stops(tmp_path):
	share = _make_share(tmp_path)
	server = lan_share.ShareServer(share, bind_host="127.0.0.1", advertise_host="127.0.0.1").start()
	try:
		link = server.link
		assert link.startswith(f"http://127.0.0.1:{server.port}/")
		downloaded = lan_share.download_share_file(link, tmp_path / "downloads")
		assert downloaded.suffix == ".qshare"
		items = read_share_manifest(downloaded)["items"]
		assert items[0]["title"] == "Cells"
		assert items[0]["course_name"] == "Biology"

		bad_link = link[:-1] + ("0" if link[-1] != "0" else "1")
		with pytest.raises(ShareError):
			lan_share.download_share_file(bad_link, tmp_path / "downloads")
	finally:
		server.stop()

	with pytest.raises(ShareError):
		lan_share.download_share_file(link, tmp_path / "downloads")
	# Stopping twice is safe.
	server.stop()


def test_download_rejects_invalid_payload_and_large_files(tmp_path):
	share = _make_share(tmp_path)
	share_bytes = share.read_bytes()

	class Handler(BaseHTTPRequestHandler):
		def log_message(self, format, *args):
			return

		def do_GET(self):
			if self.path == "/html":
				data = b"<html>not a share file</html>"
			else:
				data = share_bytes
			self.send_response(200)
			self.send_header("Content-Length", str(len(data)))
			self.end_headers()
			self.wfile.write(data)

	httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
	thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
	thread.start()
	try:
		port = httpd.server_address[1]
		downloads = tmp_path / "downloads"
		with pytest.raises(ShareError):
			lan_share.download_share_file(f"http://127.0.0.1:{port}/html", downloads)
		assert not downloads.exists() or not list(downloads.iterdir())

		with pytest.raises(ShareError):
			lan_share.download_share_file(f"http://127.0.0.1:{port}/big", downloads, max_bytes=10)
		assert not downloads.exists() or not list(downloads.iterdir())
	finally:
		httpd.shutdown()
		httpd.server_close()
		thread.join(timeout=2)
