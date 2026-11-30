"""Unit and smoke tests for DSP, lavfi filter chains, and Discord RPC speed scaling."""

from __future__ import annotations

import shutil
import subprocess
import time

import pytest

from src.dsp import EQ_BANDS, PRESETS, DSPState, build_af_chain
from src.models import Track
from src.rpc import DiscordRPC


def test_dsp_state_serialization_and_clamping() -> None:
    st = DSPState(
        eq=[-20.0, 3.5, 0.0, 15.0, -1.25],
        bass=25.0,
        distortion=-5.0,
        reverb=120.0,
        speed=3.0,
        pitch_lock=False,
        bypass=True,
        preset="custom",
    )
    assert st.eq == [-12.0, 3.5, 0.0, 12.0, -1.25]
    assert st.bass == 15.0
    assert st.distortion == 0.0
    assert st.reverb == 100.0
    assert st.speed == 2.0
    assert st.status_label() == "bypass"

    raw = st.to_dict()
    restored = DSPState.from_dict(raw)
    assert restored == st
    assert DSPState.from_dict(None) == DSPState()


def test_dsp_status_labels() -> None:
    assert DSPState().status_label() == "flat"
    assert DSPState(bypass=True, bass=10.0).status_label() == "bypass"
    assert PRESETS["slowed + reverb"].status_label() == "slowed 0.84x"
    assert DSPState(bass=6.0, reverb=40.0).status_label() == "bass+rev"
    assert DSPState(eq=[0.0, 0.0, 4.0, 0.0, 0.0]).status_label() == "eq"


def test_presets_and_build_af_chain() -> None:
    assert len(EQ_BANDS) == 5
    for key in ("flat", "bass boost", "phonk", "slowed + reverb", "nightcore", "vocal"):
        assert key in PRESETS

    assert build_af_chain(PRESETS["flat"]) == ""
    assert build_af_chain(DSPState(bass=10.0, bypass=True)) == ""

    slowed = PRESETS["slowed + reverb"]
    assert slowed.speed == pytest.approx(0.84)
    assert slowed.pitch_lock is False
    assert slowed.reverb == pytest.approx(55.0)
    chain = build_af_chain(slowed)
    assert "@rev:lavfi=[aecho=" in chain
    assert "@lim:lavfi=[alimiter=limit=0.95:attack=5:release=50]" in chain

    nightcore = PRESETS["nightcore"]
    assert nightcore.speed == pytest.approx(1.24)
    assert nightcore.pitch_lock is False

    # Pure cut EQ should not require a limiter
    cut_only = build_af_chain(DSPState(eq=[-4.0, -2.0, 0.0, 0.0, 0.0]))
    assert "@eq0:lavfi=" in cut_only
    assert "@lim:" not in cut_only


@pytest.mark.skipif(shutil.which("mpv") is None, reason="mpv not installed")
@pytest.mark.parametrize("preset_name", list(PRESETS.keys()))
def test_mpv_headless_lavfi_smoke(preset_name: str) -> None:
    chain = build_af_chain(PRESETS[preset_name])
    cmd = ["mpv", "--no-video", "--ao=null", "--length=0.2"]
    if chain:
        cmd.append(f"--af={chain}")
    cmd.append("av://lavfi:sine=frequency=440")
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    assert res.returncode == 0, f"{preset_name} failed: {res.stderr}"


def test_discord_rpc_speed_scaling_without_ipc(monkeypatch: pytest.MonkeyPatch) -> None:
    # Never spawn a real Discord IPC thread or connect to Discord
    rpc = DiscordRPC(client_id=None)
    rpc.enabled = True

    fixed_now = 1_700_000_000.0
    monkeypatch.setattr(time, "time", lambda: fixed_now)

    track = Track(
        webpage_url="https://example.com/track",
        title="Test Song",
        artist="Test Artist",
        duration=120.0,
        source="YouTube",
    )

    # At 0.75x speed, pos=30s, dur=120s -> elapsed_wall=40s, remaining_wall=120s
    rpc.update(track, position=30.0, duration=120.0, paused=False, speed=0.75)
    kind, payload = rpc._q.get_nowait()
    assert kind == "update"
    assert payload["start"] == int(fixed_now - 30.0 / 0.75)
    assert payload["end"] == int(fixed_now + (120.0 - 30.0) / 0.75)

    # At 1.25x speed, pos=25s, dur=125s -> elapsed_wall=20s, remaining_wall=80s
    rpc.update(track, position=25.0, duration=125.0, paused=False, speed=1.25)
    kind2, payload2 = rpc._q.get_nowait()
    assert kind2 == "update"
    assert payload2["start"] == int(fixed_now - 25.0 / 1.25)
    assert payload2["end"] == int(fixed_now + (125.0 - 25.0) / 1.25)


def test_default_client_id_decodes_valid_snowflake_without_ipc() -> None:
    from src.rpc import default_client_id

    cid = default_client_id()
    assert cid.isdigit()
    assert 17 <= len(cid) <= 20
