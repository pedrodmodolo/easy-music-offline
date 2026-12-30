import sys, zipfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import app

def test_valid_url():
    assert app.valid_youtube_url("https://www.youtube.com/watch?v=abc123")
    assert app.valid_youtube_url("https://youtu.be/abc123")
    assert app.valid_youtube_url("https://www.youtube.com/shorts/abc123")
    assert not app.valid_youtube_url("https://example.com/watch?v=abc")
    assert not app.valid_youtube_url("não é link")

def test_tracks_from_chapters():
    info = {"title": "Show", "duration": 600, "chapters": [
        {"title": "Abertura", "start_time": 0, "end_time": 180},
        {"title": "Segunda", "start_time": 180, "end_time": 600}]}
    t = app.tracks_from_info(info)
    assert [x["title"] for x in t] == ["Abertura", "Segunda"]
    assert t[0]["duration_label"] == "3:00" and t[1]["start_label"] == "3:00"

def test_tracks_without_chapters():
    t = app.tracks_from_info({"title": "Solo", "duration": 95, "chapters": []})
    assert len(t) == 1 and t[0]["end"] == 95 and t[0]["duration_label"] == "1:35"

def test_split_and_zip(tmp_path):
    import subprocess
    src = tmp_path / "audio.mp3"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi",
                    "-i", "sine=frequency=440:duration=6",
                    "-codec:a", "libmp3lame", "-b:a", "192k", str(src)],
                   check=True, capture_output=True)
    tracks = [{"title": "Parte Um", "start": 0, "end": 3},
              {"title": "Parte Dois", "start": 3, "end": 6}]
    files = app.split_tracks(src, tracks, "mp3-192", tmp_path)
    assert [f.name for f in files] == ["01 - Parte Um.mp3", "02 - Parte Dois.mp3"]
    z = app.make_zip(files, tmp_path / "tudo.zip")
    assert zipfile.ZipFile(z).namelist() == [f.name for f in files]

def test_metadata_and_cover(tmp_path):
    import subprocess, json
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                    "color=c=red:s=300x300", "-frames:v", "1",
                    str(tmp_path / "capa.jpg")], check=True, capture_output=True)
    src = tmp_path / "audio.mp3"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=6", "-codec:a",
                    "libmp3lame", str(src)], check=True, capture_output=True)
    files = app.split_tracks(
        src, [{"title": "Um", "start": 0, "end": 3},
              {"title": "Dois", "start": 3, "end": 6}],
        "mp3-192", tmp_path, album="Álbum X", artist="Artista Y",
        cover=tmp_path / "capa.jpg")
    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "quiet", "-print_format", "json",
         "-show_format", "-show_streams", str(files[1])],
        capture_output=True, text=True).stdout)
    tags = probe["format"]["tags"]
    assert tags["title"] == "Dois" and tags["track"] == "2/2"
    assert tags["album"] == "Álbum X" and tags["artist"] == "Artista Y"
    assert any(s.get("disposition", {}).get("attached_pic")
               for s in probe["streams"])
