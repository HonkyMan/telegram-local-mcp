import pytest
from test_vault import MemoryBackend

from telegram_local_mcp import profiles as profile_module
from telegram_local_mcp import vault as vault_module
from telegram_local_mcp.vault import Credentials, Vault, VaultError

LEGACY = Credentials(12345, "a" * 32, "legacy-session")
WORK = Credentials(12345, "a" * 32, "work-session")
HOME = Credentials(12345, "a" * 32, "home-session")


@pytest.fixture
def backend(monkeypatch, tmp_path):
    instance = MemoryBackend()
    monkeypatch.setenv("TG_LOCAL_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(vault_module, "_native_backend_types", lambda: (MemoryBackend,))
    monkeypatch.setattr(vault_module.keyring, "get_keyring", lambda: instance)
    return instance


def test_legacy_profile_keeps_session_and_draft_key_when_another_is_added(backend):
    Vault().save(LEGACY)
    legacy_key = Vault().local_key()
    profiles = profile_module.Profiles()
    assert profiles.names() == ["default"]
    assert profiles.application() == (12345, "a" * 32)

    profiles.add("work", WORK)
    assert profiles.names() == ["default", "work"]
    with profiles.lease() as active:
        assert active.name == "default"
        assert (active.root / "outbox").parent == profiles.root
        assert active.vault.load() == LEGACY
        assert active.vault.local_key() == legacy_key

    profiles.select("work")
    with profile_module.Profiles().lease() as active:
        assert active.name == "work"
        assert active.vault.load() == WORK
        assert active.root != profiles.root
        assert active.vault.local_key() != legacy_key


def test_first_profile_becomes_active_and_later_registration_keeps_selection(backend):
    profiles = profile_module.Profiles()
    assert profiles.names() == []
    assert profiles.application() is None

    assert profiles.add("work", WORK) is True
    assert profiles.add("home", HOME) is False
    with profiles.lease() as active:
        assert active.name == "work"
        assert active.vault.load() == WORK
    assert profiles.names() == ["home", "work"]
    assert profiles.application() == (12345, "a" * 32)


def test_switch_during_live_profile_lease_returns_busy_and_keeps_selection(backend):
    profiles = profile_module.Profiles()
    profiles.add("work", WORK)
    profiles.add("home", HOME)

    with profiles.lease() as active:
        with profiles.lease() as parallel:
            assert parallel.name == active.name == "work"
        with pytest.raises(profile_module.ProfileError, match="profile_busy"):
            profile_module.Profiles().select("home")
        assert active.vault.load() == WORK

    profiles.select("home")
    with profiles.lease() as active:
        assert active.name == "home"
        assert active.vault.load() == HOME


def test_removed_profile_disables_active_without_selecting_another(backend):
    profiles = profile_module.Profiles()
    Vault().save(LEGACY)
    profiles.add("work", WORK)
    profiles.select("work")

    with profiles.lease(exclusive=True) as active:
        active.vault.delete()

    with profiles.lease() as active:
        assert active.name is None
        assert active.vault.load() is None
        assert active.root != profiles.root
    assert profiles.names() == ["default"]
    assert profiles.application() == (12345, "a" * 32)
    profiles.select("default")
    with profiles.lease() as active:
        assert active.vault.load() == LEGACY


def test_read_lease_cannot_delete_selected_session(backend):
    profiles = profile_module.Profiles()
    profiles.add("work", WORK)
    with (
        profiles.lease() as active,
        pytest.raises(profile_module.ProfileError, match="profile_write_lease_required"),
    ):
        active.vault.delete()
    assert profiles.names() == ["work"]


def test_duplicate_or_unknown_name_cannot_overwrite_or_switch(backend):
    profiles = profile_module.Profiles()
    profiles.add("work", WORK)
    with pytest.raises(profile_module.ProfileError, match="profile_already_exists"):
        profiles.add("work", HOME)
    with pytest.raises(profile_module.ProfileError, match="profile_not_found"):
        profiles.select("home")
    with profiles.lease() as active:
        assert active.vault.load() == WORK


@pytest.mark.parametrize("name", ["", "../drafts", "a/b", "тест", "a" * 33])
def test_unsafe_profile_name_is_rejected(backend, name):
    profiles = profile_module.Profiles()
    with pytest.raises(profile_module.ProfileError, match="invalid_profile_name"):
        profiles.add(name, WORK)
    assert not profiles.names()


def test_native_store_failure_cannot_publish_partial_profile(backend, monkeypatch):
    profiles = profile_module.Profiles()
    profiles.add("work", WORK)
    original_set = backend.set_password

    def unavailable(service, name, value):
        if "home-session" in value:
            raise RuntimeError("backend unavailable")
        return original_set(service, name, value)

    monkeypatch.setattr(backend, "set_password", unavailable)
    with pytest.raises(VaultError, match="credential_store_failed"):
        profiles.add("home", HOME)
    assert profiles.names() == ["work"]
    with profiles.lease() as active:
        assert active.vault.load() == WORK

    monkeypatch.setattr(backend, "set_password", original_set)
    profiles.add("home", HOME)
    assert profiles.names() == ["home", "work"]


def test_profiles_with_different_application_credentials_are_rejected(backend):
    profiles = profile_module.Profiles()
    profiles.add("work", WORK)
    with pytest.raises(profile_module.ProfileError, match="application_credentials_mismatch"):
        profiles.add("home", Credentials(54321, "b" * 32, "other-session"))
    assert profiles.names() == ["work"]
    assert profiles.application() == (12345, "a" * 32)


def test_enrollment_precheck_rejects_duplicate_name(backend):
    profiles = profile_module.Profiles()
    profiles.add("work", WORK)
    profiles.check_add("home")
    with pytest.raises(profile_module.ProfileError, match="profile_already_exists"):
        profiles.check_add("work")


def test_interrupted_enrollment_never_activates_and_can_be_retried(backend, monkeypatch):
    profiles = profile_module.Profiles()
    profiles.add("work", WORK)
    original_set = backend.set_password

    def interrupt(service, name, value):
        original_set(service, name, value)
        if "interrupted-session" in value:
            raise KeyboardInterrupt()

    monkeypatch.setattr(backend, "set_password", interrupt)
    with pytest.raises(KeyboardInterrupt):
        profiles.add("home", Credentials(12345, "a" * 32, "interrupted-session"))
    assert profiles.names() == ["work"]
    with profiles.lease() as active:
        assert active.vault.load() == WORK

    monkeypatch.setattr(backend, "set_password", original_set)
    profiles.add("home", HOME)
    assert not any("interrupted-session" in value for value in backend.values.values())
    profiles.select("home")
    with profiles.lease() as active:
        assert active.vault.load() == HOME


def test_pinned_vault_cannot_be_reused_after_lease(backend):
    profiles = profile_module.Profiles()
    profiles.add("work", WORK)
    profiles.add("home", HOME)
    with profiles.lease() as previous:
        assert previous.vault.load() == WORK

    profiles.select("home")
    with pytest.raises(profile_module.ProfileError, match="profile_lease_closed"):
        previous.vault.load()
