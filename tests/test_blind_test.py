import sys
from pathlib import Path

import pytest

# Ensure repository root is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from spectogram import (
	BlindTestSession,
	compute_binomial_p_value,
	format_bitrate,
	format_filesize,
	format_time_ms,
)


def test_compute_binomial_p_value():
	# 5 out of 5 correct (one-tailed)
	p5_5 = compute_binomial_p_value(5, 5, p=0.5, two_tailed=False)
	assert pytest.approx(p5_5, 0.001) == 0.03125

	# 10 out of 10 correct (one-tailed)
	p10_10 = compute_binomial_p_value(10, 10, p=0.5, two_tailed=False)
	assert pytest.approx(p10_10, abs=1e-5) == 0.000976

	# 5 out of 10 (random chance)
	p5_10 = compute_binomial_p_value(5, 10, p=0.5, two_tailed=False)
	assert pytest.approx(p5_10, abs=1e-2) == 0.623

	# Two-tailed equal split (5 vs 5)
	p_equal = compute_binomial_p_value(5, 10, p=0.5, two_tailed=True)
	assert p_equal == 1.0

	# Edge cases
	assert compute_binomial_p_value(0, 0) == 1.0
	assert compute_binomial_p_value(1, 0) == 1.0


def test_blind_test_session_preference():
	file1 = "/path/to/track_original.flac"
	file2 = "/path/to/track_lossy.mp3"

	session = BlindTestSession(file1, file2, mode="preference", total_rounds=5)
	assert session.total_rounds == 5
	assert session.current_round == 1
	assert not session.is_finished

	# Sample mapping should map A and B to file1 and file2 (order randomized)
	round1_map = session.get_current_mapping()
	assert set(round1_map.keys()) == {"A", "B"}
	assert set(round1_map.values()) == {file1, file2}

	# Vote in round 1 for "A"
	mapped_file_a = round1_map["A"]
	session.submit_vote("A")
	assert len(session.trials) == 1
	assert session.trials[0]["choice"] == "A"
	assert session.trials[0]["preferred_file"] == mapped_file_a
	assert session.current_round == 2

	# Complete remaining rounds
	for _ in range(4):
		session.submit_vote("A")

	assert session.is_finished
	stats = session.compute_statistics()
	assert stats["total_trials"] == 5
	assert stats["preference_counts"][file1] + stats["preference_counts"][file2] == 5
	assert "p_value" in stats
	assert "winner_file" in stats


def test_blind_test_session_abx():
	file1 = "/path/to/reference.wav"
	file2 = "/path/to/compressed.wav"

	session = BlindTestSession(file1, file2, mode="abx", total_rounds=10)
	assert session.mode == "abx"

	for _ in range(10):
		target_x = session.get_target_x()
		assert target_x in ("A", "B")
		# Submit correct answer
		session.submit_vote(target_x)

	assert session.is_finished
	stats = session.compute_statistics()
	assert stats["correct_count"] == 10
	assert stats["total_trials"] == 10
	assert stats["accuracy_pct"] == 100.0
	assert stats["p_value"] < 0.01


def test_format_helpers():
	assert format_time_ms(0) == "00:00.0"
	assert format_time_ms(65400) == "01:05.4"
	assert format_bitrate(320000) == "320 kbps"
	assert format_bitrate(None) == "Unknown"
	assert format_filesize(1048576) == "1.0 MB"
	assert format_filesize(None) == "Unknown"
