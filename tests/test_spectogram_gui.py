import os
import sys
from pathlib import Path

import numpy as np
import pytest
from PyQt6.QtWidgets import QApplication, QSizePolicy

# Ensure repository root is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from spectogram import (
	AudioSyncController,
	BlindScrubberWidget,
	FastAudioProcessor,
	MainWindow,
)


# Ensure QApplication exists in offscreen mode
@pytest.fixture(scope="session")
def qapp():
	os.environ["QT_QPA_PLATFORM"] = "offscreen"
	app = QApplication.instance()
	if app is None:
		app = QApplication(sys.argv)
	return app


def test_audio_sync_controller(qapp):
	controller = AudioSyncController()
	assert controller.active_track == "A"
	assert controller.master_volume == 80
	assert not controller.loop_enabled

	# Track switching
	controller.set_active_track("B")
	assert controller.active_track == "B"
	controller.set_active_track("X")
	assert controller.active_track == "X"

	# Volume & Gain offset
	controller.set_volume(50)
	assert controller.master_volume == 50
	controller.set_gain_offset(3.0)
	assert controller.gain_offset_db == 3.0

	# Looping
	controller.set_loop(True, start_ms=1000, end_ms=5000)
	assert controller.loop_enabled
	assert controller.loop_start_ms == 1000
	assert controller.loop_end_ms == 5000


def test_scrubber_widget(qapp):
	scrubber = BlindScrubberWidget()
	envelope = np.sin(np.linspace(0, 10, 500)).astype(np.float32)
	scrubber.set_data(envelope, duration_ms=10000)
	assert scrubber.duration_ms == 10000

	scrubber.set_position(2500)
	assert scrubber.position_ms == 2500

	scrubber.set_loop(True, 1000, 4000)
	assert scrubber.loop_enabled
	assert scrubber.loop_start_ms == 1000
	assert scrubber.loop_end_ms == 4000


def test_blind_test_widget_flow(qapp, tmp_path):
	# Create dummy audio files
	f1 = str(tmp_path / "original.wav")
	f2 = str(tmp_path / "compressed.mp3")
	with open(f1, "wb") as f:
		f.write(b"RIFF" + b"\x00" * 100)
	with open(f2, "wb") as f:
		f.write(b"ID3" + b"\x00" * 100)

	main_window = MainWindow()
	widget = main_window.blind_widget

	# Create dummy spectrogram data
	t_env = np.linspace(0, 5.0, 1000)
	env = np.sin(t_env).astype(np.float32)
	Pxx_db = np.zeros((64, 64))
	bins = np.linspace(0, 5.0, 64)
	freqs = np.linspace(0, 22050, 64)
	psd_mag_db = np.zeros(64)
	psd_freqs = np.linspace(0, 22050, 64)

	data1 = (t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, f1)
	data2 = (t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, f2)
	meta1 = {
		"filepath": f1,
		"filename": "original.wav",
		"codec_name": "PCM_S16LE",
		"sample_rate": 44100,
		"bit_rate": 1411200,
		"channels": 2,
		"duration": 5.0,
		"size": 882000,
		"rms": 0.2,
		"rms_db": -14.0,
	}
	meta2 = {
		"filepath": f2,
		"filename": "compressed.mp3",
		"codec_name": "MP3",
		"sample_rate": 44100,
		"bit_rate": 320000,
		"channels": 2,
		"duration": 5.0,
		"size": 200000,
		"rms": 0.22,
		"rms_db": -13.2,
	}

	# Feed data to main window & widget
	main_window.meta1 = meta1
	main_window.meta2 = meta2
	main_window.data1 = data1
	main_window.data2 = data2
	main_window._on_mode_change(5)
	main_window.show()
	widget.set_files(data1, data2, meta1, meta2)

	assert widget.session is not None
	assert widget.session.total_rounds == 5
	assert not widget.deck_card.isHidden()
	assert widget.reveal_card.isHidden()

	# Sample switching
	widget.select_sample("B")
	assert widget.audio.active_track == "B"
	assert widget.btn_sample_b.isChecked()

	widget.select_sample("A")
	assert widget.audio.active_track == "A"
	assert widget.btn_sample_a.isChecked()

	# Test Voting for 5 rounds
	for r in range(1, 6):
		assert widget.session.current_round == r
		widget.submit_vote("A")

	# After 5 rounds, session should be finished and reveal screen shown
	assert widget.session.is_finished
	assert not widget.reveal_card.isHidden()
	assert widget.deck_card.isHidden()

	# Test switching to Swipe inspect from the reveal card
	widget.inspectRequested.emit(1)
	assert main_window.current_mode == "swipe"
	assert main_window.stack.currentIndex() == 1


def test_audio_sync_single_player_playback(qapp, tmp_path):
	f1 = str(tmp_path / "song1.wav")
	f2 = str(tmp_path / "song2.wav")
	with open(f1, "wb") as f:
		f.write(b"RIFF" + b"\x00" * 100)
	with open(f2, "wb") as f:
		f.write(b"RIFF" + b"\x00" * 100)

	controller = AudioSyncController()
	controller.set_files(f1, f2)
	controller.set_active_track("1")

	# Both players should not play at same time; other player must be muted with 0 volume
	controller.play()
	assert controller.player2.isMuted()
	assert controller.player2.volume() == 0

	# Switch track to 2: player1 should be muted with 0 volume
	controller.set_active_track("2")
	assert controller.player1.isMuted()
	assert controller.player1.volume() == 0

	# Seeking should maintain mute/volume protection
	controller.seek(1500)
	assert controller.player1.isMuted()
	assert controller.player1.volume() == 0


def test_toggle_view_file_name_display(qapp, tmp_path):
	f1 = str(tmp_path / "master_mix.flac")
	f2 = str(tmp_path / "encoded_audio.m4a")
	with open(f1, "wb") as f:
		f.write(b"fLaC" + b"\x00" * 100)
	with open(f2, "wb") as f:
		f.write(b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 100)

	main_window = MainWindow()
	t_env = np.linspace(0, 5.0, 500)
	env = np.zeros(500, dtype=np.float32)
	Pxx_db = np.zeros((32, 32))
	bins = np.linspace(0, 5.0, 32)
	freqs = np.linspace(0, 22050, 32)
	psd_mag_db = np.zeros(32)
	psd_freqs = np.linspace(0, 22050, 32)

	data1 = (t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, f1)
	data2 = (t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, f2)
	limits = main_window.calculate_global_limits()

	toggle_canvas = main_window.toggle_canvas
	toggle_canvas.draw_data(data1, data2, limits)

	# Initially showing File 1
	assert not toggle_canvas.showing_f2
	wave_title = toggle_canvas.ax_wave.get_title()
	assert "master_mix.flac" in wave_title
	assert not wave_title.startswith("F1:")

	# Toggle to File 2
	toggle_canvas.showing_f2 = True
	toggle_canvas._update_visibility()
	wave_title2 = toggle_canvas.ax_wave.get_title()
	assert "encoded_audio.m4a" in wave_title2
	assert not wave_title2.startswith("F2:")


def test_blind_widget_layout_constraints(qapp):
	main_window = MainWindow()
	widget = main_window.blind_widget

	# Verify round badge has compact fixed height
	assert widget.lbl_round_badge.maximumHeight() == 28
	# Verify deck and vote cards have Fixed vertical size policy to prevent stretching
	assert widget.deck_card.sizePolicy().verticalPolicy() == QSizePolicy.Policy.Fixed
	assert widget.vote_card.sizePolicy().verticalPolicy() == QSizePolicy.Policy.Fixed


def test_audio_sync_time_offset(qapp, tmp_path):
	f1 = str(tmp_path / "track1.wav")
	f2 = str(tmp_path / "track2.wav")
	with open(f1, "wb") as f:
		f.write(b"RIFF" + b"\x00" * 100)
	with open(f2, "wb") as f:
		f.write(b"RIFF" + b"\x00" * 100)

	controller = AudioSyncController()
	controller.set_files(f1, f2)
	controller.set_time_offset(150)
	assert controller.time_offset_ms == 150

	controller.seek(2000)
	assert controller.player1.position() == 2000
	assert controller.player2.position() == 2150

	# When player 2 is active, virtual position remains relative to File 1
	controller.set_active_track("2")
	assert controller.position() == 2000


def test_auto_align_detection(qapp, tmp_path):
	main_window = MainWindow()
	widget = main_window.blind_widget

	# Synthetic signals with known 200ms delay over 5s duration
	dur = 5.0
	t = np.linspace(0, dur, 1000)
	env1 = np.sin(2 * np.pi * 3 * t) * (t > 0.5)
	# env2 delayed by 200ms
	env2 = np.sin(2 * np.pi * 3 * (t - 0.2)) * (t > 0.7)

	Pxx_db = np.zeros((16, 16))
	bins = np.linspace(0, dur, 16)
	freqs = np.linspace(0, 22050, 16)
	psd_mag_db = np.zeros(16)
	psd_freqs = np.linspace(0, 22050, 16)

	f1 = str(tmp_path / "a.wav")
	f2 = str(tmp_path / "b.wav")
	widget.data1 = (t, env1.astype(np.float32), Pxx_db, bins, freqs, psd_mag_db, psd_freqs, f1)
	widget.data2 = (t, env2.astype(np.float32), Pxx_db, bins, freqs, psd_mag_db, psd_freqs, f2)

	widget.auto_align_files()
	detected = widget.spin_offset.value()
	# Expect ~200ms within sampling resolution
	assert abs(detected - 200) < 30

	# Test manual nudge buttons
	widget._nudge_offset(50)
	assert widget.spin_offset.value() == detected + 50
	widget._nudge_offset(-10)
	assert widget.spin_offset.value() == detected + 40


def test_relative_path_resolution(qapp, tmp_path):
	sub = tmp_path / "subdir"
	sub.mkdir()
	rel_file = sub / "track.wav"
	rel_file.write_bytes(b"RIFF" + b"\x00" * 50)

	orig_cwd = os.getcwd()
	try:
		os.chdir(str(tmp_path))
		rel_path = os.path.join("subdir", "track.wav")
		assert not os.path.isabs(rel_path)

		# 1. FastAudioProcessor
		processor = FastAudioProcessor(rel_path)
		assert os.path.isabs(processor.filepath)
		assert processor.filepath == str(rel_file.resolve())

		# 2. AudioSyncController
		controller = AudioSyncController()
		controller.set_files(rel_path, rel_path)
		assert os.path.isabs(controller.file1)
		assert os.path.isabs(controller.file2)
		url1 = controller.player1.source().toString()
		assert url1.startswith("file:///")
		assert not url1.startswith("file:subdir")

		# 3. set_mapping with relative path
		controller.set_mapping({"A": rel_path, "B": rel_path})
		assert os.path.isabs(controller.mapping["A"])
		assert controller.mapping["A"] == str(rel_file.resolve())
	finally:
		os.chdir(orig_cwd)


def test_all_canvases_basename_display(qapp):
	main_window = MainWindow()
	t_env = np.linspace(0, 1.0, 100)
	env = np.zeros(100, dtype=np.float32)
	Pxx_db = np.zeros((16, 16))
	bins = np.linspace(0, 1.0, 16)
	freqs = np.linspace(0, 22050, 16)
	psd_mag_db = np.zeros(16)
	psd_freqs = np.linspace(0, 22050, 16)

	f1 = os.path.join("some", "nested", "directory", "alpha.flac")
	f2 = os.path.join("another", "subfolder", "beta.m4a")

	data1 = (t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, f1)
	data2 = (t_env, env, Pxx_db, bins, freqs, psd_mag_db, psd_freqs, f2)
	limits = main_window.calculate_global_limits()

	# 1. ToggleCanvas
	main_window.toggle_canvas.draw_data(data1, data2, limits)
	assert main_window.toggle_canvas.fname1 == "alpha.flac"
	assert main_window.toggle_canvas.fname2 == "beta.m4a"

	# 2. SwipeCanvas
	main_window.swipe_canvas.draw_swipe(data1, data2, limits)
	swipe_title = main_window.swipe_canvas.fig._suptitle.get_text()
	assert "alpha.flac vs beta.m4a" in swipe_title

	# 3. OnionSkinCanvas
	main_window.onion_canvas.draw_onion(data1, data2, limits)
	onion_title = main_window.onion_canvas.fig._suptitle.get_text()
	assert "alpha.flac & beta.m4a" in onion_title

	# 4. OverlayCanvas
	main_window.overlay_canvas.draw_overlay(data1, data2, limits)
	overlay_title = main_window.overlay_canvas.fig._suptitle.get_text()
	assert "alpha.flac & beta.m4a" in overlay_title


def test_blind_widget_no_duplicate_display_reveal():
	import ast

	import spectogram

	with open(spectogram.__file__, encoding="utf-8") as f:
		tree = ast.parse(f.read())

	blind_widget_class = None
	for node in ast.walk(tree):
		if isinstance(node, ast.ClassDef) and node.name == "BlindTestWidget":
			blind_widget_class = node
			break

	assert blind_widget_class is not None
	methods = [n.name for n in blind_widget_class.body if isinstance(n, ast.FunctionDef)]
	assert methods.count("_display_reveal") == 1


def test_audio_sync_controller_gain_offset_attenuation(qapp):
	controller = AudioSyncController()
	controller.set_volume(80)

	# Case 1: Positive gain offset (File 1 is louder by 6 dB)
	# File 1 should be attenuated, File 2 should remain at master volume
	controller.set_gain_offset(6.0)

	controller.set_active_track("1")
	# Attenuation factor: 10^(-6/20) = ~0.501, 80 * 0.501 = 40.08 -> 40 / 100 = 0.40
	assert abs(controller.audio_output1.volume() - 0.40) < 0.02
	assert controller.audio_output2.volume() == 0.0

	controller.set_active_track("2")
	# Player 2 should NOT be boosted above master volume ceiling
	assert abs(controller.audio_output2.volume() - 0.80) < 0.01
	assert controller.audio_output1.volume() == 0.0

	# Case 2: Negative gain offset (File 2 is louder by 6 dB)
	# File 1 should remain at master volume, File 2 should be attenuated
	controller.set_gain_offset(-6.0)

	controller.set_active_track("1")
	assert abs(controller.audio_output1.volume() - 0.80) < 0.01

	controller.set_active_track("2")
	assert abs(controller.audio_output2.volume() - 0.40) < 0.02


def test_fast_audio_processor_probe_null_channels_and_sr(monkeypatch, tmp_path):
	import json
	import subprocess

	fake_file = tmp_path / "test.wav"
	fake_file.write_bytes(b"dummy")

	processor = FastAudioProcessor(str(fake_file))

	# Mock ffprobe returning explicit nulls
	probe_stdout = json.dumps(
		{
			"streams": [{"codec_name": "pcm_s16le", "channels": None, "sample_rate": None}],
			"format": {"duration": "1.0", "size": "100"},
		}
	)

	def fake_subprocess_run(cmd, **kwargs):
		if cmd[0] == "ffprobe":
			return subprocess.CompletedProcess(cmd, 0, stdout=probe_stdout)
		if cmd[0] == "ffmpeg":
			# Return 1 second of silence float32
			silence = np.zeros(44100, dtype=np.float32).tobytes()
			return subprocess.CompletedProcess(cmd, 0, stdout=silence)
		raise ValueError(f"Unexpected command {cmd}")

	monkeypatch.setattr(subprocess, "run", fake_subprocess_run)

	meta_received = []
	processor.metadata.connect(lambda m: meta_received.append(m))
	processor.run()

	assert len(meta_received) == 1
	assert meta_received[0]["channels"] == 2
	assert meta_received[0]["sample_rate"] == 44100
