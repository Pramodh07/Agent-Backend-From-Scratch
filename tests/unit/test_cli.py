from __future__ import annotations

import threading

import pytest

from app import cli


def test_build_parser_requires_command() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(["create-api-key", "--name", "demo"])
    assert args.command == "create-api-key"
    assert args.name == "demo"
    with pytest.raises(SystemExit):
        parser.parse_args([])


def test_main_prints_created_key(monkeypatch, capsys) -> None:
    async def fake_create(name: str) -> tuple[str, str]:
        assert name == "demo"
        return "sk_live_example", "key-id"

    monkeypatch.setattr(cli, "create_api_key", fake_create)
    # ``cli.main`` relies on ``asyncio.run``, which clears the current event
    # loop for the calling thread. Run it on a worker thread so the session
    # event loop owned by pytest-asyncio is left untouched.
    result: dict[str, int] = {}

    def run() -> None:
        result["code"] = cli.main(["create-api-key", "--name", "demo"])

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()

    assert result["code"] == 0
    output = capsys.readouterr().out
    assert "key-id" in output
    assert "sk_live_example" in output
    assert "SHA-256" in output
