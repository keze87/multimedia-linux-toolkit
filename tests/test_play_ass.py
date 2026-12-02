import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure repository root is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from play_ass import (
	build_mpv_command,
	create_playlist_m3u,
	launch_mpv,
	main,
	scan_media_ass_pairs,
)


def test_scan_media_ass_pairs(tmp_path):
	# Valid pair 1 (mkv + ass)
	(tmp_path / "ep01.mkv").write_bytes(b"video data")
	(tmp_path / "ep01.ass").write_text("[Script Info]\nTitle: Ep 01", encoding="utf-8")

	# Valid pair 2 in subfolder (mp4 + ass)
	sub = tmp_path / "season2"
	sub.mkdir()
	(sub / "ep02.mp4").write_bytes(b"video data 2")
	(sub / "ep02.ass").write_text("[Script Info]\nTitle: Ep 02", encoding="utf-8")

	# Video with only .srt (not .ass) -> should be excluded
	(tmp_path / "movie.mkv").write_bytes(b"movie data")
	(tmp_path / "movie.srt").write_text("1\n00:00:00 --> 00:00:01\nHi", encoding="utf-8")

	# Standalone .ass with no media -> should be excluded
	(tmp_path / "orphan.ass").write_text("standalone ass", encoding="utf-8")

	# Unsupported extension with matching .ass -> should be excluded
	(tmp_path / "doc.txt").write_text("text doc", encoding="utf-8")
	(tmp_path / "doc.ass").write_text("not media", encoding="utf-8")

	results = scan_media_ass_pairs(tmp_path)
	result_names = {p.name for p in results}
	assert result_names == {"ep01.mkv", "ep02.mp4"}


def test_scan_media_ass_pairs_custom_extensions(tmp_path):
	(tmp_path / "ep01.mkv").write_bytes(b"video data")
	(tmp_path / "ep01.ass").write_text("sub", encoding="utf-8")
	(tmp_path / "ep02.mp4").write_bytes(b"video data")
	(tmp_path / "ep02.ass").write_text("sub", encoding="utf-8")

	# Only allow .mkv
	results = scan_media_ass_pairs(tmp_path, extensions={".mkv"})
	assert len(results) == 1
	assert results[0].name == "ep01.mkv"


def test_scan_media_ass_pairs_invalid_path(tmp_path):
	nonexistent = tmp_path / "nonexistent"
	assert scan_media_ass_pairs(nonexistent) == []

	file_path = tmp_path / "file.txt"
	file_path.write_text("test", encoding="utf-8")
	assert scan_media_ass_pairs(file_path) == []


def test_create_playlist_m3u_tempfile(tmp_path):
	f1 = tmp_path / "v1.mkv"
	f2 = tmp_path / "v2.mp4"
	f1.touch()
	f2.touch()

	playlist_path = create_playlist_m3u([f1, f2], shuffle=False)
	assert playlist_path.exists()
	assert playlist_path.suffix == ".m3u"

	content = playlist_path.read_text(encoding="utf-8").splitlines()
	assert content == [str(f1.resolve()), str(f2.resolve())]

	# Clean up temp file
	playlist_path.unlink()


def test_create_playlist_m3u_custom_output(tmp_path):
	f1 = tmp_path / "a.mkv"
	f2 = tmp_path / "b.mp4"
	f1.touch()
	f2.touch()

	custom_out = tmp_path / "my_playlist.m3u"
	returned_path = create_playlist_m3u([f1, f2], output_path=custom_out, shuffle=False)

	assert returned_path == custom_out.resolve()
	assert custom_out.exists()
	content = custom_out.read_text(encoding="utf-8").splitlines()
	assert content == [str(f1.resolve()), str(f2.resolve())]


def test_build_mpv_command():
	cmd_basic = build_mpv_command("/tmp/playlist.m3u")
	assert cmd_basic == ["mpv", "/tmp/playlist.m3u"]

	cmd_full = build_mpv_command(
		"/tmp/playlist.m3u",
		loop=True,
		fullscreen=True,
		extra_args=["--volume=80"],
	)
	assert cmd_full == [
		"mpv",
		"/tmp/playlist.m3u",
		"--loop-playlist=inf",
		"--fs",
		"--volume=80",
	]


def test_launch_mpv():
	with patch("play_ass.subprocess.Popen") as mock_popen:
		mock_popen.return_value = MagicMock()
		proc = launch_mpv(["mpv", "/tmp/list.m3u"], detach=True)

		assert mock_popen.called
		args, kwargs = mock_popen.call_args
		assert args[0] == ["mpv", "/tmp/list.m3u"]
		if sys.platform != "win32":
			assert kwargs.get("start_new_session") is True
		assert proc is not None


def test_launch_mpv_windows_detach():
	with (
		patch("play_ass.sys.platform", "win32"),
		patch("play_ass.subprocess.Popen") as mock_popen,
	):
		mock_popen.return_value = MagicMock()
		proc = launch_mpv(["mpv", "C:\\list.m3u"], detach=True)

		assert mock_popen.called
		_, kwargs = mock_popen.call_args
		assert "start_new_session" not in kwargs
		assert "creationflags" in kwargs
		assert kwargs["creationflags"] & 0x00000008
		assert kwargs["creationflags"] & 0x00000200
		assert proc is not None


def test_launch_mpv_no_detach():
	with patch("play_ass.subprocess.Popen") as mock_popen:
		mock_popen.return_value = MagicMock()
		proc = launch_mpv(["mpv", "/tmp/list.m3u"], detach=False)

		assert mock_popen.called
		_, kwargs = mock_popen.call_args
		assert "start_new_session" not in kwargs
		assert "creationflags" not in kwargs
		assert proc is not None


def test_main_cli_dry_run(tmp_path, capsys):
	(tmp_path / "ep01.mkv").touch()
	(tmp_path / "ep01.ass").touch()

	with patch("play_ass.launch_mpv") as mock_launch:
		exit_code = main([str(tmp_path), "--dry-run"])

	assert exit_code == 0
	mock_launch.assert_not_called()
	captured = capsys.readouterr()
	assert "Found 1 media files" in captured.out
	assert "ep01.mkv" in captured.out


def test_main_cli_no_files(tmp_path, capsys):
	exit_code = main([str(tmp_path)])
	assert exit_code == 1
	captured = capsys.readouterr()
	assert "No media files with matching .ass subtitles found" in captured.out


def test_main_cli_nonexistent_folder(capsys):
	exit_code = main(["/nonexistent_folder_abc"])
	assert exit_code == 1
	captured = capsys.readouterr()
	assert "does not exist" in captured.err


def test_main_cli_launch_success(tmp_path, capsys):
	(tmp_path / "ep01.mkv").touch()
	(tmp_path / "ep01.ass").touch()
	custom_playlist = tmp_path / "output.m3u"

	with patch("play_ass.launch_mpv") as mock_launch:
		exit_code = main(
			[
				str(tmp_path),
				"--no-shuffle",
				"--loop",
				"--fs",
				"-o",
				str(custom_playlist),
			]
		)

	assert exit_code == 0
	mock_launch.assert_called_once()
	cmd = mock_launch.call_args[0][0]
	assert "--loop-playlist=inf" in cmd
	assert "--fs" in cmd
	assert str(custom_playlist) in cmd
	assert custom_playlist.exists()

	captured = capsys.readouterr()
	assert "Queueing 1 matched files" in captured.out


def test_create_playlist_m3u_shuffle(tmp_path):
	entries = [tmp_path / "a.mkv", tmp_path / "b.mkv"]
	p = create_playlist_m3u(entries, shuffle=True)
	assert p.exists()


def test_main_cli_playlist_creation_oserror(tmp_path, capsys):
	(tmp_path / "ep01.mkv").touch()
	(tmp_path / "ep01.ass").touch()
	with patch("play_ass.create_playlist_m3u", side_effect=OSError("Disk full")):
		exit_code = main([str(tmp_path)])
	assert exit_code == 1
	assert "Error creating playlist: Disk full" in capsys.readouterr().err


def test_main_cli_launch_mpv_error(tmp_path, capsys):
	(tmp_path / "ep01.mkv").touch()
	(tmp_path / "ep01.ass").touch()
	with patch("play_ass.launch_mpv", side_effect=OSError("mpv not found")):
		exit_code = main([str(tmp_path)])
	assert exit_code == 1
	assert "Failed to launch mpv: mpv not found" in capsys.readouterr().err


def test_play_ass_entrypoint(tmp_path):
	import runpy

	script = str(Path(__file__).resolve().parents[1] / "play_ass.py")
	with (
		patch.object(sys, "argv", ["play_ass.py", str(tmp_path), "--dry-run"]),
		patch("sys.exit") as mock_exit,
	):
		runpy.run_path(script, run_name="__main__")
		mock_exit.assert_called_once_with(1)
