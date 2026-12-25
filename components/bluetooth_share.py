"""Send or receive a share file with the system Bluetooth file transfer tool.

Windows has a built-in Bluetooth File Transfer program (fsquirt.exe). Linux
has bluetooth-sendto. Both show a small system window; Quizzhare only opens
that window and gives short instructions. No extra packages are needed.
"""

import os
from pathlib import Path
import shutil
import subprocess
import sys

from components.peer_share import SHARE_EXT


class BluetoothShareError(RuntimeError):
	pass


def find_bluetooth_tool() -> str | None:
	"""Return the path of the system Bluetooth file tool, if it exists."""
	if sys.platform.startswith("win"):
		windows_dir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows"
		candidate = Path(windows_dir) / "System32" / "fsquirt.exe"
		if candidate.is_file():
			return str(candidate)
		return shutil.which("fsquirt.exe")
	if sys.platform.startswith("linux"):
		return shutil.which("bluetooth-sendto")
	return None


def send_via_bluetooth(file_path: str | Path) -> str:
	"""Open the system Bluetooth send window for one share file."""
	path = Path(file_path)
	if not path.is_file():
		raise BluetoothShareError("Share file was not found.")
	if sys.platform == "darwin":
		raise BluetoothShareError(
			"macOS has no built-in Bluetooth file send. Use AirDrop or local network sharing instead."
		)
	tool = find_bluetooth_tool()
	if not tool:
		raise BluetoothShareError("Bluetooth file transfer is not available on this computer.")
	if sys.platform.startswith("win"):
		args = [tool, "-send"]
		instruction = (
			"Bluetooth File Transfer opened. Pick the other device, then choose the share file. "
			"Use Copy path above if the file window asks for it."
		)
	else:
		args = [tool, str(path)]
		instruction = "Bluetooth send window opened with the share file selected. Pick the other device."
	try:
		subprocess.Popen(args)
	except OSError as error:
		raise BluetoothShareError(f"Could not open Bluetooth file transfer: {error}") from error
	return instruction


def receive_via_bluetooth() -> str:
	"""Open the system Bluetooth receive window."""
	if sys.platform.startswith("win"):
		tool = find_bluetooth_tool()
		if not tool:
			raise BluetoothShareError("Bluetooth file transfer is not available on this computer.")
		try:
			subprocess.Popen([tool, "-receive"])
		except OSError as error:
			raise BluetoothShareError(f"Could not open Bluetooth file transfer: {error}") from error
		return (
			f"Bluetooth File Transfer opened to receive files. Accept the incoming file and save it with the {SHARE_EXT} "
			"ending. After it arrives, paste or browse to its path above and click Import."
		)
	if sys.platform.startswith("linux"):
		raise BluetoothShareError(
			"Automatic Bluetooth receiving is not available here. Use your system Bluetooth app to receive the file, then import it."
		)
	if sys.platform == "darwin":
		raise BluetoothShareError(
			"macOS has no built-in Bluetooth file receive. Use AirDrop or local network sharing instead."
		)
	raise BluetoothShareError("Bluetooth receiving is not available on this computer.")
