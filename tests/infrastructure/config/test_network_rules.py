# -*- coding: utf-8 -*-

import pytest

from agent.domain.approvals import (
    ManagedNetworkRule,
    NetworkDecision,
    NetworkProtocol,
)
from infrastructure.config.network_rules import NetworkRuleStore
from tests.fixtures import public_identifiers as published


def test_persistent_network_rule_updates_memory_and_local_rules(tmp_path) -> None:
    rules_path = tmp_path / published.DEFAULT_HOME / "rules" / "default.rules"
    manager = NetworkRuleStore(
        workspace_root=tmp_path,
        rules_paths=(),
        writable_rules_path=rules_path,
    )
    manager.persist_network_rule(ManagedNetworkRule(
        host="api.example.com",
        protocol=NetworkProtocol.HTTPS,
        decision=NetworkDecision.ALLOW,
        port=443,
    ))
    manager.persist_network_rule(ManagedNetworkRule(
        host="api.example.com",
        protocol=NetworkProtocol.HTTPS,
        decision=NetworkDecision.ALLOW,
        port=443,
    ))

    assert rules_path.read_text(encoding="utf-8") == (
        'network_rule(host="api.example.com", protocol="https", decision="allow", port=443)\n'
    )
    assert manager.rules[0].host == "api.example.com"
    assert manager.rules[0].port == 443


def test_network_rule_persistence_rejects_denied_target(tmp_path) -> None:
    rules_path = tmp_path / "default.rules"
    manager = NetworkRuleStore(
        workspace_root=tmp_path,
        rules_paths=(),
        writable_rules_path=rules_path,
    )
    with pytest.raises(ValueError, match="only allow"):
        manager.persist_network_rule(ManagedNetworkRule(
            host="api.example.com",
            protocol=NetworkProtocol.HTTPS,
            decision=NetworkDecision.DENY,
        ))
    assert not rules_path.exists()
    assert not manager.rules


def test_network_store_never_interprets_commands_or_executes_rules(tmp_path) -> None:
    path = tmp_path / "default.rules"
    source = (
        'prefix_rule(pattern=["echo"], decision="allow")\n'
        'network_rule(host="ignored", protocol="https", decision="prompt")\n'
        'network_rule(host="ignored", protocol="https", decision="allow", port=True)\n'
        'network_rule(host=unknown(), protocol="https", decision="allow")\n'
        'network_rule(host="test.example", protocol="https", decision="allow", port=8443)'
    )
    path.write_text(source, encoding="utf-8")
    store = NetworkRuleStore(tmp_path, rules_paths=[path], writable_rules_path=path)
    assert store.rules == [ManagedNetworkRule("test.example", NetworkProtocol.HTTPS, NetworkDecision.ALLOW, 8443)]
    store.persist_network_rule(ManagedNetworkRule("local.test", NetworkProtocol.HTTP, NetworkDecision.ALLOW))
    assert path.read_text(encoding="utf-8").startswith(source + "\n")
    assert NetworkRuleStore(tmp_path, rules_paths=[path]).rules == store.rules
