"""Regression tests for bugs found while editing a real Kdenlive 25.x project."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

from kdenlive_mcp import server, validate
from kdenlive_mcp.errors import ToolError
from kdenlive_mcp.mltxml import MltProject
from kdenlive_mcp.render import RenderRequest


def _empty_track_playlists(project_path: str, track: int) -> None:
    """Make a track look the way Kdenlive saves an unused track: both of its
    playlists are bare ``<playlist id="..."/>`` elements with no children."""
    project = MltProject.load(project_path)
    seq = project.active_sequence()
    for playlist in seq.tracks[track - 1].playlists:
        for child in list(playlist):
            playlist.remove(child)
    project.save()


def _root_children(project_path: str) -> list[ET.Element]:
    return list(ET.parse(project_path).getroot())


# --------------------------------------------------------------------------
# empty tracks
# --------------------------------------------------------------------------


def test_track_with_childless_playlists_is_readable(project: str):
    _empty_track_playlists(project, 2)

    tracks = server.kdenlive_tracks(project)
    assert tracks["count"] == 3
    assert tracks["tracks"][1]["clip_count"] == 0
    assert tracks["tracks"][1]["length_frames"] == 0

    assert server.kdenlive_clips(project, track=2)["tracks"][0]["clips"] == []
    assert server.kdenlive_project_info(project)["ok"]
    assert server.kdenlive_sequences(project)["count"] == 1


def test_clip_can_be_added_to_a_track_with_childless_playlists(
    project: str, sample_media: dict[str, Path]
):
    _empty_track_playlists(project, 1)
    server.kdenlive_add_clip(project, str(sample_media["red.mp4"]), track=1, position=5)
    clips = server.kdenlive_clips(project, track=1)["tracks"][0]["clips"]
    assert [clip["position_frame"] for clip in clips] == [5]


# --------------------------------------------------------------------------
# media validation on native Windows
# --------------------------------------------------------------------------


def test_windows_media_path_is_not_rewritten_outside_wsl(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(validate, "is_wsl", lambda: False)
    resolved = validate.resolve_media_path(SimpleNamespace(path=None), "C:/Videos/clip.mp4")
    assert resolved == Path("C:/Videos/clip.mp4")


def test_windows_media_path_is_mapped_under_wsl(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(validate, "is_wsl", lambda: True)
    resolved = validate.resolve_media_path(SimpleNamespace(path=None), "C:/Videos/clip.mp4")
    assert resolved.as_posix() == "/mnt/c/Videos/clip.mp4"


# --------------------------------------------------------------------------
# document structure after edits
# --------------------------------------------------------------------------


def test_set_track_property_keeps_properties_before_tracks(project: str):
    server.kdenlive_set_track_property(
        project, track=1, properties={"kdenlive:custom_flag": "1"}
    )
    track_id = server.kdenlive_tracks(project)["tracks"][0]["track_id"]
    tractor = next(el for el in _root_children(project) if el.get("id") == track_id)
    tags = [child.tag for child in tractor]
    assert tags.index("track") > max(i for i, tag in enumerate(tags) if tag == "property")
    assert server.kdenlive_validate_project(project, check_media=False)["error_count"] == 0


def test_add_track_keeps_the_project_tractor_last(project: str):
    result = server.kdenlive_add_track(project, kind="video", name="Extra")
    children = _root_children(project)
    ids = [child.get("id") for child in children]

    last = children[-1]
    assert last.tag == "tractor"
    assert any(
        p.get("name") == "kdenlive:projectTractor" and p.text == "1"
        for p in last.findall("property")
    )
    # The new track and its playlists are defined before the sequence that
    # references them.
    sequence_uuid = server.kdenlive_sequences(project)["sequences"][0]["uuid"]
    new_tractor = children[ids.index(result["track_id"])]
    for track_el in new_tractor.findall("track"):
        assert ids.index(track_el.get("producer")) < ids.index(sequence_uuid)
    assert ids.index(result["track_id"]) < ids.index(sequence_uuid)

    report = server.kdenlive_validate_project(project, check_media=False)
    assert report["error_count"] == 0 and report["warning_count"] == 0


# --------------------------------------------------------------------------
# trimming does not ripple
# --------------------------------------------------------------------------


def _two_clips(project: str, media: Path) -> tuple[str, str]:
    server.kdenlive_add_clip(project, str(media), track=1, position=0, duration=40)
    server.kdenlive_add_clip(project, str(media), track=1, position=60, duration=20)
    clips = server.kdenlive_clips(project, track=1)["tracks"][0]["clips"]
    return clips[0]["clip_id"], clips[1]["clip_id"]


def test_shortening_a_clip_leaves_later_clips_in_place(
    project: str, sample_media: dict[str, Path]
):
    first, _ = _two_clips(project, sample_media["blue.mp4"])
    server.kdenlive_trim_clip(project, clip=first, track=1, new_duration=25)
    clips = server.kdenlive_clips(project, track=1)["tracks"][0]["clips"]
    assert [(c["position_frame"], c["length_frames"]) for c in clips] == [(0, 25), (60, 20)]


def test_lengthening_a_clip_uses_the_following_gap(
    project: str, sample_media: dict[str, Path]
):
    first, _ = _two_clips(project, sample_media["blue.mp4"])
    server.kdenlive_trim_clip(project, clip=first, track=1, new_duration=60)
    clips = server.kdenlive_clips(project, track=1)["tracks"][0]["clips"]
    assert [(c["position_frame"], c["length_frames"]) for c in clips] == [(0, 60), (60, 20)]


def test_lengthening_a_clip_into_the_next_one_is_refused(
    project: str, sample_media: dict[str, Path]
):
    first, _ = _two_clips(project, sample_media["blue.mp4"])
    with pytest.raises(ToolError):
        server.kdenlive_trim_clip(project, clip=first, track=1, new_duration=61)


# --------------------------------------------------------------------------
# render options
# --------------------------------------------------------------------------


def test_render_scale_size_maps_to_width_and_height(tmp_path: Path):
    request = RenderRequest(project=tmp_path / "p.kdenlive", output=tmp_path / "o.mp4", scale="360x640")
    args = request.consumer_args()
    assert "width=360" in args and "height=640" in args
    assert not any(arg.startswith("scale=") for arg in args)


def test_render_numeric_scale_is_passed_through(tmp_path: Path):
    request = RenderRequest(project=tmp_path / "p.kdenlive", output=tmp_path / "o.mp4", scale="0.5")
    assert "scale=0.5" in request.consumer_args()
