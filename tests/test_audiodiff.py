import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Ensure repository root is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from audiodiff import (
	AudioMatch,
	DiffResult,
	_ask_yes_no,
	compare_directories,
	get_audio_files,
	get_audio_fingerprint,
	main,
	parse_directory_durations,
	update_matched_in_b,
)


@pytest.fixture
def temp_audio_tree(tmp_path):
	"""Create a temporary directory tree with audio and non-audio files."""
	folder_a = tmp_path / "folder_a"
	folder_b = tmp_path / "folder_b"
	folder_a.mkdir()
	folder_b.mkdir()

	sub_a = folder_a / "sub"
	sub_a.mkdir()

	# Create files in folder_a
	(folder_a / "track1.mp3").write_bytes(b"dummy mp3")
	(folder_a / "track2.flac").write_bytes(b"dummy flac")
	(folder_a / "readme.txt").write_text("not audio")
	(sub_a / "track3.m4a").write_bytes(b"dummy m4a")

	# Create files in folder_b
	(folder_b / "track1_copy.aac").write_bytes(b"dummy aac")
	(folder_b / "other.wav").write_bytes(b"dummy wav")
	(folder_b / "cover.jpg").write_bytes(b"dummy jpg")

	return folder_a, folder_b


def test_get_audio_files(temp_audio_tree):
	folder_a, folder_b = temp_audio_tree

	files_a = list(get_audio_files(folder_a))
	file_names_a = {Path(p).name for p in files_a}
	assert file_names_a == {"track1.mp3", "track2.flac", "track3.m4a"}
	assert "readme.txt" not in file_names_a

	files_b = list(get_audio_files(folder_b))
	file_names_b = {Path(p).name for p in files_b}
	assert file_names_b == {"track1_copy.aac", "other.wav"}
	assert "cover.jpg" not in file_names_b


def test_parse_directory_durations(temp_audio_tree):
	folder_a, _ = temp_audio_tree

	def fake_get_duration(filepath):
		p = Path(filepath).name
		if p == "track1.mp3":
			return 180.5
		return None

	with patch("audiodiff.get_audio_duration", side_effect=fake_get_duration):
		durations = parse_directory_durations(folder_a)

	track1_path = str(folder_a / "track1.mp3")
	assert track1_path in durations
	assert durations[track1_path] == 180.5
	# track2 and track3 returned None -> neither should be in result
	assert str(folder_a / "track2.flac") not in durations
	assert str(folder_a / "sub" / "track3.m4a") not in durations


def test_get_audio_fingerprint_caching():
	cache = {}
	fake_fp = [0x12345678] * 16

	with (
		patch("audiodiff.get_chromaprint_fp", return_value=None) as mock_chroma,
		patch("audiodiff.compute_haitsma_kalker_fp", return_value=fake_fp) as mock_hk,
	):
		fp1 = get_audio_fingerprint("/dummy/song.flac", duration=200.0, cache=cache)
		assert fp1 == fake_fp
		assert "/dummy/song.flac" in cache
		assert mock_chroma.call_count == 1
		assert mock_hk.call_count == 1

		# Second call should use cache without recomputing
		fp2 = get_audio_fingerprint("/dummy/song.flac", duration=200.0, cache=cache)
		assert fp2 == fake_fp
		assert mock_chroma.call_count == 1
		assert mock_hk.call_count == 1


def test_compare_directories_exact_match(tmp_path):
	dir_a = tmp_path / "a"
	dir_b = tmp_path / "b"
	dir_a.mkdir()
	dir_b.mkdir()

	file_a = str(dir_a / "song_a.flac")
	file_b = str(dir_b / "song_b.mp3")

	# Mock durations: matching duration within 0.5s
	durations_a = {file_a: 180.0}
	durations_b = {file_b: 180.5}

	# Bit-identical 32-bit sub-fingerprint sequence -> similarity = 1.0
	fixed_fp = [0xAAAAAAAA] * 16

	with (
		patch("audiodiff.parse_directory_durations", side_effect=[durations_a, durations_b]),
		patch("audiodiff.get_audio_fingerprint", return_value=fixed_fp),
	):
		result = compare_directories(dir_a, dir_b)

	assert isinstance(result, DiffResult)
	assert len(result.matches) == 1
	assert result.matches[0].path_a == file_a
	assert result.matches[0].path_b == file_b
	assert pytest.approx(result.matches[0].similarity, abs=1e-3) == 1.0
	assert result.only_in_a == []
	assert result.only_in_b == []


def test_compare_directories_duration_mismatch(tmp_path):
	dir_a = tmp_path / "a"
	dir_b = tmp_path / "b"
	dir_a.mkdir()
	dir_b.mkdir()

	file_a = str(dir_a / "song_a.flac")
	file_b = str(dir_b / "song_b.mp3")

	# Difference is 10s (> default 1.5s tolerance)
	durations_a = {file_a: 180.0}
	durations_b = {file_b: 190.0}

	with (
		patch("audiodiff.parse_directory_durations", side_effect=[durations_a, durations_b]),
		patch("audiodiff.get_audio_fingerprint") as mock_fp,
	):
		result = compare_directories(dir_a, dir_b)

	# Fingerprinting should never be called when duration doesn't match
	assert mock_fp.call_count == 0
	assert len(result.matches) == 0
	assert result.only_in_a == [file_a]
	assert result.only_in_b == [file_b]


def test_compare_directories_low_similarity(tmp_path):
	dir_a = tmp_path / "a"
	dir_b = tmp_path / "b"
	dir_a.mkdir()
	dir_b.mkdir()

	file_a = str(dir_a / "song_a.flac")
	file_b = str(dir_b / "song_b.mp3")

	durations_a = {file_a: 180.0}
	durations_b = {file_b: 180.2}

	# Opposite bit patterns -> similarity = 0.0
	vec_a = [0x00000000] * 16
	vec_b = [0xFFFFFFFF] * 16

	def fake_fp(filepath, duration, cache=None):
		return vec_a if filepath == file_a else vec_b

	with (
		patch("audiodiff.parse_directory_durations", side_effect=[durations_a, durations_b]),
		patch("audiodiff.get_audio_fingerprint", side_effect=fake_fp),
	):
		result = compare_directories(dir_a, dir_b, similarity_threshold=0.95)

	assert len(result.matches) == 0
	assert result.only_in_a == [file_a]
	assert result.only_in_b == [file_b]


def test_compare_directories_custom_tolerance_and_threshold(tmp_path):
	dir_a = tmp_path / "a"
	dir_b = tmp_path / "b"
	dir_a.mkdir()
	dir_b.mkdir()

	file_a = str(dir_a / "song_a.flac")
	file_b = str(dir_b / "song_b.mp3")

	durations_a = {file_a: 180.0}
	durations_b = {file_b: 183.0}  # 3s difference (exceeds default 1.5s, within 4.0s)

	vec_a = [0xFFFFFFFF] * 16
	vec_b = [0xFFFFFFFE] * 16  # 31/32 bits match (~0.969 similarity)

	def fake_fp(filepath, duration, cache=None):
		return vec_a if filepath == file_a else vec_b

	with (
		patch("audiodiff.parse_directory_durations", side_effect=[durations_a, durations_b]),
		patch("audiodiff.get_audio_fingerprint", side_effect=fake_fp),
	):
		# With tolerance=4.0, candidate is matched
		result = compare_directories(
			dir_a,
			dir_b,
			duration_tolerance=4.0,
			similarity_threshold=0.90,
		)

	assert len(result.matches) == 1
	assert result.only_in_a == []
	assert result.only_in_b == []


def test_compare_directories_progress_callback(tmp_path):
	dir_a = tmp_path / "a"
	dir_b = tmp_path / "b"
	dir_a.mkdir()
	dir_b.mkdir()

	durations_a = {str(dir_a / "s1.mp3"): 100.0, str(dir_a / "s2.mp3"): 120.0}
	durations_b = {}

	progress_calls = []

	def on_progress(cur, total, path):
		progress_calls.append((cur, total, path))

	with patch("audiodiff.parse_directory_durations", side_effect=[durations_a, durations_b]):
		compare_directories(dir_a, dir_b, progress_cb=on_progress)

	assert len(progress_calls) == 2
	assert progress_calls[0][0] == 1
	assert progress_calls[0][1] == 2
	assert progress_calls[1][0] == 2
	assert progress_calls[1][1] == 2


def test_main_cli_json(tmp_path, capsys):
	dir_a = tmp_path / "folder_a"
	dir_b = tmp_path / "folder_b"
	dir_a.mkdir()
	dir_b.mkdir()

	mock_result = DiffResult(
		folder_a=str(dir_a),
		folder_b=str(dir_b),
		matches=[AudioMatch(path_a="a.mp3", path_b="b.mp3", similarity=0.987)],
		only_in_a=["unique_a.flac"],
		only_in_b=["unique_b.flac"],
	)

	with patch("audiodiff.compare_directories", return_value=mock_result):
		exit_code = main([str(dir_a), str(dir_b), "--json"])

	assert exit_code == 0
	captured = capsys.readouterr()
	data = json.loads(captured.out)
	assert data["folder_a"] == str(dir_a)
	assert len(data["matches"]) == 1
	assert data["matches"][0]["similarity"] == 0.987
	assert data["only_in_a"] == ["unique_a.flac"]
	assert data["only_in_b"] == ["unique_b.flac"]


def test_main_cli_missing_directories(capsys):
	exit_code = main(["/nonexistent/path/a", "/nonexistent/path/b"])
	assert exit_code == 1
	captured = capsys.readouterr()
	assert "does not exist" in captured.err


def test_main_cli_human_output(tmp_path, capsys):
	dir_a = tmp_path / "a"
	dir_b = tmp_path / "b"
	dir_a.mkdir()
	dir_b.mkdir()

	mock_result = DiffResult(
		folder_a=str(dir_a),
		folder_b=str(dir_b),
		matches=[AudioMatch(path_a="/path/a/hit.mp3", path_b="/path/b/hit.mp3", similarity=0.999)],
		only_in_a=["/path/a/solo.mp3"],
		only_in_b=["/path/b/extra.mp3"],
	)

	with patch("audiodiff.compare_directories", return_value=mock_result):
		exit_code = main([str(dir_a), str(dir_b), "--tolerance", "2.0", "--threshold", "0.90", "-q"])

	assert exit_code == 0
	captured = capsys.readouterr()
	assert "Matched Songs: 1" in captured.out
	assert "hit.mp3 <-> hit.mp3 (sim: 0.999)" in captured.out
	assert "Songs ONLY in" in captured.out
	assert "/path/a/solo.mp3" in captured.out
	assert "/path/b/extra.mp3" in captured.out


def test_get_audio_fingerprint_short_signal():
	# Audio signal shorter than n_fft + hop_size (e.g. 500 samples)
	short_y = [0.5] * 500

	with (
		patch("audiodiff.get_chromaprint_fp", return_value=None),
		patch("audiodiff.load_audio_samples", return_value=short_y),
	):
		fp = get_audio_fingerprint("/path/short.wav", duration=0.05, cache={})

	assert isinstance(fp, list)
	assert fp == []


def test_parse_directory_durations_general_exception(tmp_path):
	d = tmp_path / "d"
	d.mkdir()
	(d / "track.mp3").write_bytes(b"data")
	with patch("audiodiff.get_audio_duration", return_value=None):
		durations = parse_directory_durations(d)
		assert durations == {}


def test_compare_directories_fingerprint_exception(tmp_path):
	dir_a = tmp_path / "a"
	dir_b = tmp_path / "b"
	dir_a.mkdir()
	dir_b.mkdir()
	(dir_a / "song_a.mp3").write_bytes(b"1")
	(dir_b / "song_b.mp3").write_bytes(b"2")

	# Test exception on a
	with (
		patch(
			"audiodiff.parse_directory_durations",
			side_effect=[
				{str(dir_a / "song_a.mp3"): 120.0},
				{str(dir_b / "song_b.mp3"): 120.0},
			],
		),
		patch("audiodiff.get_audio_fingerprint", side_effect=RuntimeError("librosa error a")),
	):
		result = compare_directories(dir_a, dir_b)
		assert result.matches == []
		assert str(dir_a / "song_a.mp3") in result.only_in_a
		assert str(dir_b / "song_b.mp3") in result.only_in_b

	# Test exception on b
	with (
		patch(
			"audiodiff.parse_directory_durations",
			side_effect=[
				{str(dir_a / "song_a.mp3"): 120.0},
				{str(dir_b / "song_b.mp3"): 120.0},
			],
		),
		patch("audiodiff.get_audio_fingerprint", side_effect=[[0xFFFFFFFF] * 16, RuntimeError("fp error b")]),
	):
		result_b = compare_directories(dir_a, dir_b)
		assert result_b.matches == []


def test_main_cli_folder_b_missing(tmp_path, capsys):
	dir_a = tmp_path / "a"
	dir_a.mkdir()
	exit_code = main([str(dir_a), "/nonexistent/b"])
	assert exit_code == 1
	assert "does not exist or is not a directory" in capsys.readouterr().err


def test_main_cli_verbose_progress(tmp_path, capsys):
	dir_a = tmp_path / "a"
	dir_b = tmp_path / "b"
	dir_a.mkdir()
	dir_b.mkdir()

	mock_result = DiffResult(
		folder_a=str(dir_a),
		folder_b=str(dir_b),
		matches=[],
		only_in_a=[],
		only_in_b=[],
	)

	def fake_compare(**kwargs):
		cb = kwargs.get("progress_cb")
		if cb:
			cb(1, 1, "/path/track.mp3")
		return mock_result

	with patch("audiodiff.compare_directories", side_effect=fake_compare):
		exit_code = main([str(dir_a), str(dir_b)])
	assert exit_code == 0
	out = capsys.readouterr().out
	assert "Comparador Acústico del Carpincho" in out
	assert "track.mp3" in out


def test_update_matched_in_b_symlink_samefile_preserves_target(tmp_path):
	"""If folder_a and folder_b resolve to the same underlying file via symlink, delete_source must NOT delete it."""
	real_dir = tmp_path / "real"
	real_dir.mkdir()
	song = real_dir / "song.mp3"
	song.write_bytes(b"audio data")

	link_dir = tmp_path / "link"
	link_dir.symlink_to(real_dir)

	match = AudioMatch(path_a=str(link_dir / "song.mp3"), path_b=str(real_dir / "song.mp3"), similarity=1.0)
	update_matched_in_b([match], link_dir, real_dir, delete_source=True, show_progress=False)

	assert song.exists()
	assert song.read_bytes() == b"audio data"


def test_update_matched_in_b_cleans_temp_on_replace_error(tmp_path):
	"""If os.replace fails after copying temp_dest, the .tmp_audiodiff file must be cleaned up."""
	dir_a = tmp_path / "a"
	dir_b = tmp_path / "b"
	dir_a.mkdir()
	dir_b.mkdir()
	file_a = dir_a / "song.mp3"
	file_b = dir_b / "song.mp3"
	file_a.write_bytes(b"new audio")
	file_b.write_bytes(b"old audio")

	match = AudioMatch(path_a=str(file_a), path_b=str(file_b), similarity=1.0)
	with patch("audiodiff.os.replace", side_effect=OSError("disk error")):
		update_matched_in_b([match], dir_a, dir_b, delete_source=False, show_progress=False)

	assert not (dir_b / "song.mp3.tmp_audiodiff").exists()
	assert file_b.read_bytes() == b"old audio"


def test_ask_yes_no_handles_eof():
	with patch("builtins.input", side_effect=EOFError):
		assert _ask_yes_no("Confirm? [s/N]: ") is False


def test_audiodiff_entrypoint(tmp_path):
	import runpy

	script = str(Path(__file__).resolve().parents[1] / "audiodiff.py")
	with (
		patch.object(sys, "argv", ["audiodiff.py", str(tmp_path), str(tmp_path), "-q"]),
		patch("sys.exit") as mock_exit,
	):
		runpy.run_path(script, run_name="__main__")
		mock_exit.assert_called_once_with(0)
