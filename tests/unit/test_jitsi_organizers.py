"""Workspace account operations delegate to the correct deployed Jitsi service."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

from mlox.application.use_cases.jitsi import organizer_operation
from tests.unit.services.test_jitsi_service import make_service


def project_for(service):
    server = SimpleNamespace(get_server_connection=lambda: nullcontext("ssh"))
    return SimpleNamespace(infrastructure=SimpleNamespace(
        get_service=lambda name: service, get_bundle_by_service=lambda value: SimpleNamespace(server=server)))


def test_account_operations_use_live_prosody_without_storing_passwords():
    service = make_service()
    service.state = "running"
    service.manage_organizer = Mock()
    service.list_organizers = Mock(return_value=["alice"])
    project = project_for(service)
    result = organizer_operation(project, name=service.name, action="add",
                                 username="alice", password="secret-123456789")
    assert result.success
    service.manage_organizer.assert_called_once_with(
        "ssh", action="add", username="alice", password="secret-123456789")
    assert "secret-123456789" not in repr(result)
    assert organizer_operation(project, name=service.name, action="list").data == {"organizers": ["alice"]}


def test_migration_applies_to_existing_installation():
    service = make_service()
    service.state = "running"
    service.apply_organizer_access = Mock()
    assert organizer_operation(project_for(service), name=service.name, action="apply").success
    service.apply_organizer_access.assert_called_once_with("ssh")


def test_unknown_or_uninitialized_services_cannot_manage_organizers():
    result = organizer_operation(project_for(None), name="missing", action="list")
    assert not result.success
    service = make_service()
    service.state = "un-initialized"
    assert not organizer_operation(project_for(service), name=service.name, action="list").success


def test_transport_errors_do_not_echo_passwords():
    service = make_service()
    service.state = "running"
    service.manage_organizer = Mock(side_effect=Exception("secret-123456789"))
    result = organizer_operation(project_for(service), name=service.name, action="reset",
                                 username="alice", password="secret-123456789")
    assert not result.success
    assert "secret-123456789" not in result.message
