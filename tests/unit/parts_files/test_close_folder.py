"""nx_close_parts and the close of parts a partially loaded assembly may use: what stays
loaded without ``force``, and the report when NX refuses a close or the call is stopped."""

from __future__ import annotations

import pytest

from nx_mcp.core import tx as core_tx
from nx_mcp.core.errors import NXError
from nx_mcp.domains.parts_files import parts as tools
from tests.kit.objects import NXException
from tests.unit.parts_files.support import call
from tests.unit.parts_files.test_close_multipart import (  # noqa: F401
    _keeps_prototypes,
    _tools,
    loaded,
)
from tests.unit.parts_files.test_part_owners import A, B, create, engineer_part


class _Unreadable:
    """NX's ComponentAssembly of a part it loaded only partially: every read raises."""

    def __getattr__(self, name):
        raise NXException(641097, "Part is only partially loaded")


def part(nx, name):
    return next(p for p in nx.session.Parts if p.Name == name)


def saved(nx, *names, folder="w", caller=A):
    """Agent parts with a file and no unsaved changes, in the background."""
    for name in names:
        create(nx, f"{folder}/{name}.prt", caller, display=False)
        part(nx, name).Save()
    return [part(nx, name) for name in names]


def partially(part_):
    part_.IsFullyLoaded = False
    part_.ComponentAssembly = _Unreadable()
    return part_


def close_all(nx, under="w", save=False, **args):
    args.setdefault("caller", A)
    done = call(nx, tools.nx_close_parts, under=under, save=save, **args)
    if done.ok:
        check(nx, done.data)
    return done


def check(nx, data):
    """``kept`` is what is still loaded, ``closed`` what is not, and nothing is in both."""
    closed = [r["name"] for r in data["closed"]]
    kept = [r["part"]["name"] for r in data["kept"]]
    assert len(closed) == len(set(closed)) == data["closed_count"]
    assert not set(closed) & set(loaded(nx)) and set(kept) <= set(loaded(nx))


def names(data):
    return sorted(r["name"] for r in data["closed"])


def reasons(data):
    return {r["part"]["name"]: r["reason"] for r in data["kept"]}


# ---- unsaved changes ----


def test_unsaved_parts_stay_loaded_whoever_changed_them_and_however_long_ago(nx):
    saved(nx, "clean", "hand", "sub", "top")
    nx.attach(part(nx, "top"), part(nx, "sub"))
    part(nx, "hand").IsModified = True  # the engineer's hand edit: no call made it
    part(nx, "sub").IsModified = True  # a pose: NX must not unload it with its assembly
    done = close_all(nx)
    assert done.ok and names(done.data) == ["clean", "top"], done
    assert set(reasons(done.data)) == {"hand", "sub"}
    assert all("unsaved changes" in why and "pose" in why for why in reasons(done.data).values())
    assert part(nx, "hand").IsModified and part(nx, "sub").IsModified
    written = close_all(nx, save=True)
    assert written.ok and names(written.data) == ["hand", "sub"] and not written.data["kept"]
    saved(nx, "again")
    part(nx, "again").IsModified = True
    forced = close_all(nx, force=True)
    assert forced.ok and names(forced.data) == ["again"]


def test_a_part_an_earlier_close_changed_stays_loaded(nx):
    first, second = saved(nx, "first", "second")
    close = first.CloseRetainUndoMarks

    def changing(*options):
        close(*options)
        second.IsModified = True

    first.CloseRetainUndoMarks = changing
    done = close_all(nx)
    assert names(done.data) == ["first"] and "unsaved changes" in reasons(done.data)["second"]


# ---- the shown part and the work part ----


@pytest.mark.parametrize("save", [False, True])
def test_the_shown_and_work_parts_and_what_they_use_stay_loaded(nx, save):
    top, leaf, work, _idle = saved(nx, "top", "leaf", "work2", "idle")
    nx.attach(top, leaf)
    nx.session.Parts.Display, nx.session.Parts.Work = top, work
    done = close_all(nx, save=save)
    assert done.ok and names(done.data) == ["idle"], done
    why = reasons(done.data)
    assert why["top"].startswith("the part NX shows") and why["work2"].startswith("the work part")
    assert "used by a loaded assembly" in why["leaf"] and "top.prt" in why["leaf"]
    assert nx.session.Parts.Display is top and nx.session.Parts.Work is work
    nothing = close_all(nx, save=save)
    assert nothing.mutation_outcome == "not_applicable" and len(nothing.data["kept"]) == 3
    assert [w["code"] for w in nothing.warnings] == ["NX_NO_EFFECT"]
    forced = close_all(nx, save=save, force=True)
    assert forced.ok and names(forced.data) == ["leaf", "top", "work2"]


# ---- a close NX refuses, a call that is stopped ----


def _refuses(part_, message="Part is locked"):
    def close(*_):
        raise NXException(7, message)

    part_.Close = part_.CloseRetainUndoMarks = close


def test_a_close_nx_refuses_keeps_that_part_and_closes_the_others(nx):
    _one, two, three = saved(nx, "one", "two", "three")
    _refuses(two)
    three.Close = three.CloseRetainUndoMarks = lambda *_: None  # NX does nothing, silently
    done = close_all(nx)
    assert done.ok and names(done.data) == ["one"], done
    assert "Part is locked" in reasons(done.data)["two"]
    assert reasons(done.data)["three"] == "NX left it loaded"


def test_an_error_after_nx_closed_the_part_still_reports_it_closed(nx, monkeypatch):
    saved(nx, "one", "two")

    def barrier(*_a, **_k):
        raise RuntimeError("after the close")

    monkeypatch.setattr(tools._saving.undo_marks, "close_barrier", barrier)
    done = close_all(nx)
    assert done.ok and names(done.data) == ["one", "two"] and done.data["kept"] == [], done


def _stop_at(monkeypatch, call_number):
    calls = []

    def checkpoint(self, done=None, total=None):
        calls.append((done, total))
        if len(calls) == call_number:
            raise NXError("NX_CANCELLED", "Cancelled", details={"reason": "cancel"})

    monkeypatch.setattr(core_tx.Tx, "checkpoint", checkpoint)
    return calls


def test_a_stopped_call_says_which_parts_are_closed(nx, monkeypatch):
    saved(nx, "one", "two", "three", "dirty")
    part(nx, "dirty").IsModified = True
    progress = _stop_at(monkeypatch, 3)
    done = close_all(nx)
    assert done.error["code"] == "NX_CANCELLED" and done.mutation_outcome == "partial", done
    details = done.error["details"]
    check(nx, details)
    assert details["reason"] == "cancel" and names(details) == ["one", "two"]
    assert list(reasons(details)) == ["dirty"]
    assert details["not_reached"] == ["w/three.prt"] and "not_reached" in done.error["hint"]
    assert progress == [(0, 3), (1, 3), (2, 3)]


def test_a_call_stopped_before_its_first_close_changed_nothing(nx, monkeypatch):
    saved(nx, "one")
    _stop_at(monkeypatch, 1)
    done = close_all(nx)
    assert done.error["code"] == "NX_CANCELLED" and done.mutation_outcome == "rolled_back", done
    assert done.error["details"]["closed"] == [] and "one" in loaded(nx)


# ---- closed and kept ----


def test_a_part_nx_unloads_with_its_assembly_is_closed_not_kept(nx):
    eng = engineer_part(nx)
    eng.IsModified = False
    (top,) = saved(nx, "top", folder="e")
    nx.attach(top, eng)
    (theirs,) = saved(nx, "theirs", folder="e", caller=B)
    nx.attach(top, theirs)
    done = close_all(nx, under="e")
    assert done.ok and names(done.data) == ["eng", "theirs", "top"], done  # the fake unloads them
    assert done.data["kept"] == []


def test_an_engineers_changed_component_outlives_the_assembly(nx):
    eng = engineer_part(nx)  # unsaved
    (top,) = saved(nx, "top", folder="e")
    nx.attach(top, eng)
    for force in (False, True):
        done = close_all(nx, under="e", force=force)
        assert done.ok and eng in nx.session.Parts and eng.IsModified, done
        assert "belongs to the engineer" in reasons(done.data)["eng"]


# ---- partially loaded parts ----


def test_a_part_a_partially_loaded_assembly_may_use_is_not_closed(nx):
    (leaf,) = saved(nx, "leaf")
    top = engineer_part(nx, "engtop.prt")
    nx.attach(top, leaf)
    partially(top)
    refused = call(nx, tools.nx_close_part, part="leaf", save=False, caller=A)
    assert refused.error["code"] == "NX_PART_IN_USE", refused
    assert refused.error["details"] == {"partially_loaded": ["e/engtop.prt"]}
    assert "force: true" in refused.error["hint"] and refused.mutation_outcome == "not_started"
    kept = close_all(nx)
    assert kept.ok and "engtop.prt, only partially loaded" in reasons(kept.data)["leaf"], kept
    assert leaf in nx.session.Parts
    forced = close_all(nx, force=True)
    assert forced.ok and leaf not in nx.session.Parts


def test_an_assembly_close_keeps_a_component_a_partially_loaded_part_may_use(nx):
    partially(engineer_part(nx, "engtop.prt"))
    washer = nx.new_part("w/washer.prt")  # brought in by the assembly
    washer.Save()
    nx.session.Parts.Display = nx.session.Parts.Work = nx.part
    create(nx, "w/kit.prt", A, display=False)  # never saved: no file can name it
    kit = part(nx, "kit")
    nx.attach(kit, washer)
    _keeps_prototypes(kit)
    done = call(nx, tools.nx_close_part, part="kit", save=False, caller=A)
    assert done.ok and [r["name"] for r in done.data["closed"]] == ["kit"], done
    (kept,) = done.data["kept_components"]
    assert kept["part"]["name"] == "washer" and "engtop.prt, only partially" in kept["reason"]


def test_a_partially_loaded_user_whose_components_nx_gives_is_a_user(nx):
    (leaf,) = saved(nx, "leaf")
    top = engineer_part(nx, "engtop.prt")
    nx.attach(top, leaf)
    top.IsFullyLoaded = False  # NX still answers for it
    refused = call(nx, tools.nx_close_part, part="leaf", save=False, force=True, caller=A)
    assert refused.error["code"] == "NX_PART_IN_USE", refused
    assert refused.error["details"] == {"parent_assemblies": ["e/engtop.prt"]}


def _partial_sub(nx):
    """top (loaded) > sub (partially loaded) > leaf, as NX shows it in top's tree."""
    leaf, sub, top, other = saved(nx, "leaf", "sub", "top", "other")
    nx.attach(top, sub).children.append(nx.attach(sub, leaf))
    _keeps_prototypes(top)  # NX 2406
    partially(sub)
    return leaf, sub, top, other


def test_a_partially_loaded_part_of_a_loaded_assembly_blocks_only_what_it_uses(nx):
    _partial_sub(nx)
    other = call(nx, tools.nx_close_part, part="other", save=False, caller=A)
    assert other.ok, other  # an unrelated part closes
    refused = call(nx, tools.nx_close_part, part="leaf", save=False, caller=A)
    assert refused.error["details"]["parent_assemblies"] == ["w/sub.prt", "w/top.prt"], refused


def test_what_a_partially_loaded_part_uses_is_remembered_after_its_assembly_closed(nx):
    _partial_sub(nx)
    top = call(nx, tools.nx_close_part, part="top", save=False, caller=A)
    assert top.ok and {"sub", "leaf", "other"} <= set(loaded(nx)), top  # created by name: stay
    refused = call(nx, tools.nx_close_part, part="leaf", save=False, caller=A)
    assert refused.error["details"] == {"parent_assemblies": ["w/sub.prt"]}, refused
    other = call(nx, tools.nx_close_part, part="other", save=False, caller=A)
    assert other.ok, other


def test_a_folder_with_partially_loaded_parts_closes_whole(nx):
    _partial_sub(nx)
    done = close_all(nx)
    assert done.ok and names(done.data) == ["leaf", "other", "sub", "top"], done
    for one in saved(nx, "pa", "pb"):  # nothing tells what either uses: both close
        partially(one)
    done = close_all(nx)
    assert done.ok and names(done.data) == ["pa", "pb"], done
