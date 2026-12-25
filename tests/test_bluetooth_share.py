from pathlib import Path
import sys

import pytest

from components import bluetooth_share
from components.bluetooth_share import BluetoothShareError


@pytest.fixture
def share_file(tmp_path):
	path = tmp_path / "Cells.qshare"
	path.write_bytes(b"share bytes")
	return path


def test_find_tool_windows_uses_system32(monkeypatch, tmp_path):
	windir = tmp_path / "Windows"
	tool = windir / "System32" / "fsquirt.exe"
	tool.parent.mkdir(parents=True)
	tool.write_bytes(b"")
	monkeypatch.setattr(sys, "platform", "win32")
	monkeypatch.setenv("WINDIR", str(windir))
	assert bluetooth_share.find_bluetooth_tool() == str(tool)


def test_find_tool_linux_and_mac(monkeypatch):
	monkeypatch.setattr(sys, "platform", "linux")
	monkeypatch.setattr(bluetooth_share.shutil, "which", lambda name: "/usr/bin/bluetooth-sendto" if name == "bluetooth-sendto" else None)
	assert bluetooth_share.find_bluetooth_tool() == "/usr/bin/bluetooth-sendto"
	monkeypatch.setattr(sys, "platform", "darwin")
	assert bluetooth_share.find_bluetooth_tool() is None


def test_send_opens_windows_bluetooth_wizard(monkeypatch, share_file):
	calls = []
	monkeypatch.setattr(sys, "platform", "win32")
	monkeypatch.setattr(bluetooth_share, "find_bluetooth_tool", lambda: r"C:\Windows\System32\fsquirt.exe")
	monkeypatch.setattr(bluetooth_share.subprocess, "Popen", lambda args: calls.append(args))
	message = bluetooth_share.send_via_bluetooth(share_file)
	assert calls == [[r"C:\Windows\System32\fsquirt.exe", "-send"]]
	assert "Bluetooth File Transfer" in message


def test_send_linux_passes_file(monkeypatch, share_file):
	calls = []
	monkeypatch.setattr(sys, "platform", "linux")
	monkeypatch.setattr(bluetooth_share, "find_bluetooth_tool", lambda: "/usr/bin/bluetooth-sendto")
	monkeypatch.setattr(bluetooth_share.subprocess, "Popen", lambda args: calls.append(args))
	bluetooth_share.send_via_bluetooth(share_file)
	assert calls == [["/usr/bin/bluetooth-sendto", str(share_file)]]


def test_send_errors(monkeypatch, tmp_path, share_file):
	monkeypatch.setattr(sys, "platform", "win32")
	monkeypatch.setattr(bluetooth_share, "find_bluetooth_tool", lambda: None)
	with pytest.raises(BluetoothShareError):
		bluetooth_share.send_via_bluetooth(share_file)
	with pytest.raises(BluetoothShareError):
		bluetooth_share.send_via_bluetooth(tmp_path / "missing.qshare")

	monkeypatch.setattr(sys, "platform", "darwin")
	with pytest.raises(BluetoothShareError) as error:
		bluetooth_share.send_via_bluetooth(share_file)
	assert "AirDrop" in str(error.value)

	monkeypatch.setattr(sys, "platform", "win32")
	monkeypatch.setattr(bluetooth_share, "find_bluetooth_tool", lambda: r"C:\Windows\System32\fsquirt.exe")

	def fail(_args):
		raise OSError("cannot start")

	monkeypatch.setattr(bluetooth_share.subprocess, "Popen", fail)
	with pytest.raises(BluetoothShareError):
		bluetooth_share.send_via_bluetooth(share_file)


def test_receive_opens_windows_wizard_and_errors_elsewhere(monkeypatch):
	calls = []
	monkeypatch.setattr(sys, "platform", "win32")
	monkeypatch.setattr(bluetooth_share, "find_bluetooth_tool", lambda: r"C:\Windows\System32\fsquirt.exe")
	monkeypatch.setattr(bluetooth_share.subprocess, "Popen", lambda args: calls.append(args))
	message = bluetooth_share.receive_via_bluetooth()
	assert calls == [[r"C:\Windows\System32\fsquirt.exe", "-receive"]]
	assert ".qshare" in message

	for platform in ("linux", "darwin", "freebsd"):
		monkeypatch.setattr(sys, "platform", platform)
		with pytest.raises(BluetoothShareError):
			bluetooth_share.receive_via_bluetooth()
