import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

# Ensure repository root is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from art import (
	ArtSearchWorker,
	SortableTableWidgetItem,
	create_session,
	fetch_deezer_artwork,
	fetch_itunes_artwork,
	get_flag_emoji,
	scan_file_info,
	similar,
)


def test_similar():
	assert similar("Pink Floyd", "Pink Floyd") == 1.0
	assert similar("pink floyd", "PINK FLOYD") == 1.0
	assert 0.6 < similar("The Beatles", "Beatles") < 1.0
	assert similar("Mozart", "AC/DC") < 0.3
	assert similar("", "") == 1.0


def test_get_flag_emoji():
	assert get_flag_emoji("US") == "🇺🇸"
	assert get_flag_emoji("ar") == "🇦🇷"
	assert get_flag_emoji("GB") == "🇬🇧"
	assert get_flag_emoji("jp") == "🇯🇵"

	# Edge cases and invalid inputs
	assert get_flag_emoji("") == "🏳️"
	assert get_flag_emoji("USA") == "🏳️"
	assert get_flag_emoji("A") == "🏳️"
	assert get_flag_emoji(None) == "🏳️"
	assert get_flag_emoji("12") == "🏳️"
	assert get_flag_emoji("éñ") == "🏳️"
	assert get_flag_emoji("áé") == "🏳️"
	assert get_flag_emoji("ñ1") == "🏳️"


def test_create_session():
	session = create_session()
	assert isinstance(session, requests.Session)
	assert "http://" in session.adapters
	assert "https://" in session.adapters


def test_sortable_table_widget_item_comparison():
	# Numerical comparison (e.g. 20 vs 100)
	item_20 = SortableTableWidgetItem("20")
	item_100 = SortableTableWidgetItem("100")
	assert item_20 < item_100
	assert not (item_100 < item_20)

	# Percentage comparison (e.g. 90% vs 100% avoiding alphabetic trap)
	item_90_pct = SortableTableWidgetItem("90%")
	item_100_pct = SortableTableWidgetItem("100%")
	assert item_90_pct < item_100_pct
	assert not (item_100_pct < item_90_pct)

	# Dash / empty fallback to -1.0
	item_dash = SortableTableWidgetItem("-")
	assert item_dash < item_20

	# String comparison fallback
	item_a = SortableTableWidgetItem("Album A")
	item_b = SortableTableWidgetItem("Album B")
	assert item_a < item_b


def test_fetch_itunes_artwork_album_mode():
	fake_response = {
		"resultCount": 1,
		"results": [
			{
				"artistName": "Daft Punk",
				"collectionName": "Discovery",
				"artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/100x100bb.jpg",
			}
		],
	}
	mock_resp = MagicMock()
	mock_resp.json.return_value = fake_response
	mock_resp.raise_for_status.return_value = None

	mock_session = MagicMock()
	mock_session.get.return_value = mock_resp

	results = fetch_itunes_artwork(
		artist="Daft Punk",
		album="Discovery",
		mode="album",
		session=mock_session,
	)

	assert len(results) == 1
	assert results[0]["source"] == "iTunes 🍏"
	assert "10000x10000bb" in results[0]["url"]
	assert results[0]["metadata"]["artist"] == "Daft Punk"
	assert results[0]["metadata"]["album"] == "Discovery"

	# Verify search parameters sent to iTunes
	_args, kwargs = mock_session.get.call_args
	assert kwargs["params"]["term"] == "Daft Punk Discovery"
	assert kwargs["params"]["entity"] == "album"


def test_fetch_itunes_artwork_title_mode():
	fake_response = {
		"resultCount": 1,
		"results": [
			{
				"artistName": "Daft Punk",
				"collectionName": "Discovery",
				"artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/100x100bb.jpg",
			}
		],
	}
	mock_resp = MagicMock()
	mock_resp.json.return_value = fake_response
	mock_session = MagicMock()
	mock_session.get.return_value = mock_resp

	results = fetch_itunes_artwork(
		title="One More Time",
		mode="title",
		session=mock_session,
	)

	assert len(results) == 1
	_args, kwargs = mock_session.get.call_args
	assert kwargs["params"]["term"] == "One More Time"
	assert kwargs["params"]["entity"] == "song"


def test_fetch_deezer_artwork_album_mode():
	fake_response = {
		"data": [
			{
				"title": "Random Access Memories",
				"artist": {"name": "Daft Punk"},
				"cover_xl": "https://e-cdns-images.dzcdn.net/images/cover/1000x1000-000000-80-0-0.jpg",
			}
		]
	}
	mock_resp = MagicMock()
	mock_resp.json.return_value = fake_response
	mock_session = MagicMock()
	mock_session.get.return_value = mock_resp

	results = fetch_deezer_artwork(
		artist="Daft Punk",
		album="Random Access Memories",
		mode="album",
		session=mock_session,
	)

	assert len(results) == 1
	assert results[0]["source"] == "Deezer 🎹"
	assert "1400x1400" in results[0]["url"]
	assert results[0]["metadata"]["artist"] == "Daft Punk"
	assert results[0]["metadata"]["album"] == "Random Access Memories"


def test_fetch_deezer_artwork_title_mode():
	fake_response = {
		"data": [
			{
				"title": "Get Lucky",
				"artist": {"name": "Daft Punk"},
				"album": {
					"title": "Random Access Memories",
					"cover_xl": "https://e-cdns-images.dzcdn.net/images/cover/500x500.jpg",
				},
			}
		]
	}
	mock_resp = MagicMock()
	mock_resp.json.return_value = fake_response
	mock_session = MagicMock()
	mock_session.get.return_value = mock_resp

	results = fetch_deezer_artwork(
		title="Get Lucky",
		mode="title",
		session=mock_session,
	)

	assert len(results) == 1
	assert results[0]["metadata"]["album"] == "Random Access Memories"
	assert "1400x1400" in results[0]["url"]


def test_scan_file_info_flac():
	mock_pic = MagicMock()
	mock_pic.width = 1200
	mock_pic.height = 1200

	mock_flac = MagicMock()
	mock_flac.__contains__.side_effect = lambda key: key == "artist"
	mock_flac.__getitem__.side_effect = lambda key: ["Miles Davis"] if key == "artist" else []
	mock_flac.pictures = [mock_pic]

	with (
		patch("art.FLAC", return_value=mock_flac),
		patch("art.shutil.which", return_value=None),
	):
		path, w, h, artist = scan_file_info("/music/kind_of_blue.flac")

	assert path == "/music/kind_of_blue.flac"
	assert w == 1200
	assert h == 1200
	assert artist == "Miles Davis"


def test_scan_file_info_m4a():
	mock_mp4 = MagicMock()
	mock_mp4.tags = {
		"\xa9ART": ["John Coltrane"],
	}

	with (
		patch("art.MP4", return_value=mock_mp4),
		patch("art.shutil.which", return_value=None),
	):
		path, _w, _h, artist = scan_file_info("/music/blue_train.m4a")

	assert path == "/music/blue_train.m4a"
	assert artist == "John Coltrane"


def test_scan_file_info_nonexistent():
	with patch("art.shutil.which", return_value=None):
		path, w, h, artist = scan_file_info("/nonexistent/song.flac")

	assert path == "/nonexistent/song.flac"
	assert w == 0
	assert h == 0
	assert artist == "song.flac"


def test_art_search_worker_isolated_temp_dir():
	import os

	from PyQt6.QtGui import QColor, QImage

	worker = ArtSearchWorker("Pink Floyd", "The Dark Side of the Moon")
	assert worker.temp_dir is not None
	temp_dir_path = worker.temp_dir.name
	assert os.path.isdir(temp_dir_path)

	# Mock candidate searches
	worker.search_itunes = lambda: [{"url": "http://example.com/cover1.jpg", "source": "iTunes"}]
	worker.search_deezer = list

	# Mock download_image to create a valid 10x10 test image
	def fake_download(url, path):
		img = QImage(10, 10, QImage.Format.Format_RGB32)
		img.fill(QColor("red"))
		img.save(path, "JPEG")
		return True

	worker.download_image = fake_download

	results_received = []

	def on_finished(results, msg):
		results_received.extend(results)

	worker.finished.connect(on_finished)
	worker.run()

	assert len(results_received) == 1
	candidate_path = results_received[0]["path"]
	# Candidate path must be inside the worker's isolated temp directory
	assert candidate_path.startswith(temp_dir_path)
	assert os.path.exists(candidate_path)

	# Cleanup
	worker.cleanup()
	assert not os.path.exists(temp_dir_path)
