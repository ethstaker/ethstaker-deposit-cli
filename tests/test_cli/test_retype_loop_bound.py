import click
import pytest

from ethstaker_deposit.cli import new_mnemonic as nm


def test_verify_mnemonic_retype_fails_fast_when_reconstruction_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nm, "reconstruct_mnemonic", lambda *args, **kwargs: None)
    with pytest.raises(click.ClickException, match="Mnemonic reconstruction failed"):
        nm.verify_mnemonic_retype("abandon " * 23 + "art", "english")


def test_verify_mnemonic_retype_terminates_after_max_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    mnemonic = "abandon " * 23 + "art"
    # Reconstruction succeeds for the generated mnemonic, but every retype returns None.
    monkeypatch.setattr(
        nm,
        "reconstruct_mnemonic",
        lambda cand, *args, **kwargs: mnemonic if cand == mnemonic else None,
    )
    monkeypatch.setattr(nm, "clear_terminal", lambda: None)
    monkeypatch.setattr(nm.click, "echo", lambda *args, **kwargs: None)
    monkeypatch.setattr(nm.click, "pause", lambda *args, **kwargs: None)
    prompts = iter(["wrong"] * 10)
    monkeypatch.setattr(nm.click, "prompt", lambda *args, **kwargs: next(prompts))

    with pytest.raises(click.ClickException, match="after 3 attempts"):
        nm.verify_mnemonic_retype(mnemonic, "english", max_attempts=3)
