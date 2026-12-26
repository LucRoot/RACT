"""The --no-network wording says what the code does, and no more.

The code: egress_ledger.is_loopback (src/ract/egress_ledger.py) is True for
localhost, 127.0.0.0/8 and ::1; the offline switch refuses every other host
(egress_ledger.py, the check that calls is_loopback before a request is sent).
So a model server on this machine still works, and a LAN address is refused.
The short help (src/ract/cli_help.py) and docs/FLAGS.md must say that.
"""

from __future__ import annotations

from pathlib import Path

from ract import cli, cli_help, egress_ledger

FLAGS = Path(__file__).resolve().parents[1] / "docs" / "FLAGS.md"
OVERCLAIM = "Send nothing over the network"
SAYS = "a model server on localhost still works"


def _short_help() -> str:
    parser = cli_help.build_discovery_parser(cli.CLI_VERBS)
    for action in parser._actions:
        if "--no-network" in action.option_strings:
            return action.help or ""
    raise AssertionError("--no-network is not in the short help")


def test_the_short_help_does_not_claim_the_network_is_fully_closed() -> None:
    text = _short_help()
    assert OVERCLAIM not in text
    assert "not this machine" in text
    assert SAYS in text


def test_the_flags_table_says_what_the_short_help_says() -> None:
    row = next(
        line
        for line in FLAGS.read_text(encoding="utf-8").splitlines()
        if line.startswith("| `--no-network`")
    )
    assert OVERCLAIM not in row
    assert "not this machine" in row
    assert SAYS in row


def test_the_code_allows_loopback_and_refuses_a_lan_address() -> None:
    # Code reference for the wording above: egress_ledger.is_loopback.
    assert egress_ledger.is_loopback("localhost")
    assert egress_ledger.is_loopback("127.0.0.1")
    assert egress_ledger.is_loopback("::1")
    assert not egress_ledger.is_loopback("192.168.1.10")
    assert not egress_ledger.is_loopback("api.example.com")
