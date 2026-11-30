"""Operator trust anchors are required at the actual Spectra mount boundary."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from test_v1_mount import _compile_test_shard


@pytest.fixture
def engine(tmp_path, monkeypatch):
    from axiom_runtime.engine import SpectraEngine

    monkeypatch.setenv("SPECTRA_DEV_MODE", "0")
    monkeypatch.setenv("SPECTRA_SYSTEM_KEY", "temporary-trust-anchor-test-vault")
    monkeypatch.delenv("SPECTRA_TRUSTED_PUBKEY", raising=False)
    eng = SpectraEngine(
        db_path=str(tmp_path / "spectra.db"),
        audit_path=str(tmp_path / "audit.jsonl"),
        cache_path=str(tmp_path / "cache.jsonl"),
    )
    yield eng
    eng.con.close()


@pytest.fixture(params=("in_process", "cli"))
def verifier_backend(request, monkeypatch):
    import axiom_runtime.engine as runtime

    if request.param == "cli":
        monkeypatch.setattr(runtime, "genesis_verify_shard", None)
        monkeypatch.setenv(
            "PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")
        )
        assert shutil.which("axm-verify"), "the CLI verification lane requires axm-verify"
    else:
        assert runtime.genesis_verify_shard is not None
    return request.param


@pytest.mark.parametrize("configured", (None, ""))
def test_trust_anchor_required_before_normal_mount(
    tmp_path, monkeypatch, engine, verifier_backend, configured
):
    shard, _key = _compile_test_shard(tmp_path)
    if configured is not None:
        monkeypatch.setenv("SPECTRA_TRUSTED_PUBKEY", configured)

    with pytest.raises(ValueError, match="SPECTRA_TRUSTED_PUBKEY"):
        engine.mount_shard(str(shard))

    assert engine._mount_specs == {}
    assert engine.catalog.get_active_mounts() == []
    assert engine.con.execute("SHOW TABLES").fetchall() == []


def test_trust_anchor_authorized_publisher_mounts_and_queries(
    tmp_path, monkeypatch, engine, verifier_backend
):
    shard, key = _compile_test_shard(tmp_path)
    monkeypatch.setenv("SPECTRA_TRUSTED_PUBKEY", str(key))

    spec = engine.mount_shard(str(shard))

    assert spec.mount_id in engine._mount_specs
    assert engine.query_json("SELECT count(*) FROM claims")["rows"][0][0] == 2


def test_trust_anchor_wrong_publisher_rejected_without_embedded_key_fallback(
    tmp_path, monkeypatch, engine, verifier_backend
):
    from axm_build.sign import hybrid1_keygen

    shard, _key = _compile_test_shard(tmp_path)
    wrong_key, _private_key = hybrid1_keygen()
    wrong = tmp_path / "wrong-publisher.pub"
    wrong.write_bytes(wrong_key)
    monkeypatch.setenv("SPECTRA_TRUSTED_PUBKEY", str(wrong))

    with pytest.raises(ValueError, match="Constitution check failed"):
        engine.mount_shard(str(shard))

    assert engine._mount_specs == {}
    assert engine.catalog.get_active_mounts() == []
    assert engine.con.execute("SHOW TABLES").fetchall() == []


def test_trust_anchor_explicit_dev_mode_retains_embedded_key_verification(
    tmp_path, monkeypatch, engine, verifier_backend
):
    shard, _key = _compile_test_shard(tmp_path)
    monkeypatch.setenv("SPECTRA_DEV_MODE", "1")

    spec = engine.mount_shard(str(shard))

    assert spec.mount_id in engine._mount_specs
    assert engine.query_json("SELECT count(*) FROM claims")["rows"][0][0] == 2


def test_trust_anchor_dev_mode_preserves_explicit_wrong_key_rejection(
    tmp_path, monkeypatch, engine, verifier_backend
):
    from axm_build.sign import hybrid1_keygen

    shard, _key = _compile_test_shard(tmp_path)
    wrong_key, _private_key = hybrid1_keygen()
    wrong = tmp_path / "wrong-publisher.pub"
    wrong.write_bytes(wrong_key)
    monkeypatch.setenv("SPECTRA_DEV_MODE", "1")
    monkeypatch.setenv("SPECTRA_TRUSTED_PUBKEY", str(wrong))

    with pytest.raises(ValueError, match="Constitution check failed"):
        engine.mount_shard(str(shard))


def test_trust_anchor_dev_layout_fallback_is_explicit(tmp_path, monkeypatch, engine):
    import axiom_runtime.engine as runtime

    monkeypatch.setenv("SPECTRA_DEV_MODE", "1")
    monkeypatch.setattr(runtime, "genesis_verify_shard", None)

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("test verifier unavailable")

    monkeypatch.setattr(runtime.subprocess, "run", unavailable)
    shard = tmp_path / "layout-only"
    shard.mkdir()
    (shard / "manifest.json").write_text("{}")
    (shard / "sig").mkdir()

    engine._verify_constitution(shard)


def test_trust_anchor_normal_mode_has_no_layout_fallback(tmp_path, monkeypatch, engine):
    import axiom_runtime.engine as runtime

    shard, key = _compile_test_shard(tmp_path)
    monkeypatch.setenv("SPECTRA_TRUSTED_PUBKEY", str(key))
    monkeypatch.setattr(runtime, "genesis_verify_shard", None)

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("test verifier unavailable")

    monkeypatch.setattr(runtime.subprocess, "run", unavailable)

    with pytest.raises(ValueError, match="verifier unavailable"):
        engine.mount_shard(str(shard))


def test_trust_anchor_demo_respects_operator_selected_normal_mode(
    tmp_path, monkeypatch, capsys
):
    import demo_query

    shard, _key = _compile_test_shard(tmp_path)
    monkeypatch.setenv("SPECTRA_DEV_MODE", "0")
    monkeypatch.setenv("SPECTRA_SYSTEM_KEY", "temporary-trust-anchor-test-vault")
    monkeypatch.delenv("SPECTRA_TRUSTED_PUBKEY", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "argv",
        ["demo_query.py", "--shard", str(shard), "--question", "Inspect this record", "--no-llm"],
    )

    with pytest.raises(SystemExit) as exc:
        demo_query.main()

    assert exc.value.code == 1
    assert not os.environ.get("SPECTRA_TRUSTED_PUBKEY")
    assert "SPECTRA_TRUSTED_PUBKEY" in capsys.readouterr().out


def test_trust_anchor_inside_shard_is_not_an_operator_anchor(
    tmp_path, monkeypatch, engine, verifier_backend
):
    shard, _key = _compile_test_shard(tmp_path)
    embedded = shard / "sig" / "publisher.pub"
    assert embedded.is_file()
    monkeypatch.setenv("SPECTRA_TRUSTED_PUBKEY", str(embedded))

    with pytest.raises(ValueError, match="outside the shard"):
        engine.mount_shard(str(shard))

    assert engine._mount_specs == {}
    assert engine.catalog.get_active_mounts() == []
    assert engine.con.execute("SHOW TABLES").fetchall() == []


def test_trust_anchor_symlink_into_shard_is_rejected(tmp_path, monkeypatch, engine):
    shard, _key = _compile_test_shard(tmp_path)
    link = tmp_path / "looks-external.pub"
    try:
        link.symlink_to(shard / "sig" / "publisher.pub")
    except OSError:
        pytest.skip("symlinks are unavailable on this platform")
    monkeypatch.setenv("SPECTRA_TRUSTED_PUBKEY", str(link))

    with pytest.raises(ValueError, match="outside the shard"):
        engine.mount_shard(str(shard))

    assert engine._mount_specs == {}
    assert engine.catalog.get_active_mounts() == []


def test_trust_anchor_dev_mode_may_name_the_embedded_key(
    tmp_path, monkeypatch, engine, verifier_backend
):
    shard, _key = _compile_test_shard(tmp_path)
    monkeypatch.setenv("SPECTRA_DEV_MODE", "1")
    monkeypatch.setenv("SPECTRA_TRUSTED_PUBKEY", str(shard / "sig" / "publisher.pub"))

    spec = engine.mount_shard(str(shard))

    assert spec.mount_id in engine._mount_specs
