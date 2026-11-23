"""
Transfer chain: the step the directory monitor hands files to.

A file is recognized, renamed and copied into the library, and the outcome is
written to the transfer history table. Recognition normally asks TheMovieDb
over the network. These tests replace MediaChain.recognize_media with a fixed
answer and the artwork download with a no-op, and run the rest for real
against the local disk and the SQLite database.
"""
import pytest

from app.chain import ChainBase
from app.chain.media import MediaChain
from app.chain.transfer import TransferChain
from app.core.context import MediaInfo
from app.db.transferhistory_oper import TransferHistoryOper
from app.schemas import FileItem
from app.schemas.types import MediaType


def local_file_item(path):
    return FileItem(storage="local", path=str(path), type="file", name=path.name,
                    basename=path.stem, extension=path.suffix[1:], size=path.stat().st_size)


@pytest.fixture
def no_artwork(monkeypatch):
    """Artwork comes from Fanart and TheMovieDb. Leave the media info as it is."""
    monkeypatch.setattr(ChainBase, "obtain_images", lambda self, mediainfo, **kwargs: mediainfo)


@pytest.fixture
def recognized_as_movie(monkeypatch, no_artwork):
    """Every recognition request answers with the same movie."""
    movie = MediaInfo()
    movie.source = "themoviedb"
    movie.type = MediaType.MOVIE
    movie.title = "Test Movie"
    movie.en_title = "Test Movie"
    movie.original_title = "Test Movie"
    movie.year = "2024"
    movie.tmdb_id = 424242
    monkeypatch.setattr(MediaChain, "recognize_media", lambda self, *args, **kwargs: movie)
    return movie


@pytest.fixture
def not_recognized(monkeypatch, no_artwork):
    """Recognition finds nothing."""
    monkeypatch.setattr(MediaChain, "recognize_media", lambda self, *args, **kwargs: None)


def test_recognized_movie_is_copied_into_library_and_recorded(media_dirs, recognized_as_movie):
    download, library = media_dirs
    src = download / "Test.Movie.2024.1080p.WEB-DL.mkv"
    src.write_bytes(b"\0" * 4096)

    ok, message = TransferChain().do_transfer(fileitem=local_file_item(src), background=False)

    assert ok, message
    copied = list(library.rglob("*.mkv"))
    assert len(copied) == 1
    assert src.exists(), "copy mode leaves the source in place"
    history = TransferHistoryOper().get_by_src(str(src), storage="local")
    assert history is not None
    assert history.status is True
    assert history.tmdbid == 424242


def test_unrecognized_file_is_recorded_as_failed_and_left_alone(media_dirs, not_recognized):
    download, library = media_dirs
    src = download / "Unknown.Thing.1080p.mkv"
    src.write_bytes(b"\0" * 4096)

    ok, message = TransferChain().do_transfer(fileitem=local_file_item(src), background=False)

    assert ok is False
    assert list(library.rglob("*")) == []
    history = TransferHistoryOper().get_by_src(str(src), storage="local")
    assert history is not None
    assert history.status is False
