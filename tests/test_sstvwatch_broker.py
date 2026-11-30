"""The broker's side of the SSTV watch: the SSTV page proxy, and the processing queue's priority
for Starlab's own (fast) audio decoders."""

from __future__ import annotations



from aobs.web.sstvwatch_proxy import READ_PATHS
from test_archive import recorded
from test_processing_watchdog import analyze, controlled
from test_scheduler import env  # noqa: F401  (fixture)


def test_the_sstv_page_proxy_forwards_only_the_gallery_and_its_files():
    for ok in ("images", "facets", "images/12", "images/12/image", "images/12/thumb", "images/12/audio", "images/12/iq"):
        assert READ_PATHS.fullmatch(ok), ok
    for bad in ("images/12/../../etc", "release", "images/x", "status.json", "images/12/raw"):
        assert not READ_PATHS.fullmatch(bad), bad


def test_sstv_and_aprs_decodes_go_ahead_of_satdump_in_the_queue(env):
    jid, _ = recorded(env, satdump={"enabled": False}, postprocess={"decode": False})
    proc = controlled(env)
    slow, fast = analyze(proc, jid), analyze(proc, jid)
    proc._set(slow, kind="decode", resolved={"pipeline": "meteor_m2-x_lrpt"})
    proc._set(fast, kind="decode", resolved={"pipeline": "sstv"})
    proc.step()
    assert proc.current["attempt_id"] == fast                 # queued later, started first
    assert proc.attempt(slow)["status"] == "queued"
