"""Сцена Изумрудска в Minecraft:
uv run python -m izumrudsk.stage --trace runs/demo.jsonl [--follow] [--speed 4] [--dry-run] [--layout scenarios/stage_default.json]
"""
from __future__ import annotations

import argparse

from .admin_client import AdminClient
from .director import Director
from .layout import load_layout


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Режиссёр сцены Изумрудска в Minecraft (этап A)")
    ap.add_argument("--trace", required=True, help="трасса JSONL (готовая или дописываемая)")
    ap.add_argument("--follow", action="store_true",
                    help="читать дописываемую трассу и вести сцену в темпе --speed тиков/с")
    ap.add_argument("--speed", type=float, default=4.0, help="тиков симуляции в секунду (по умолчанию 4)")
    ap.add_argument("--dry-run", action="store_true", help="не ходить в сеть: только печатать команды")
    ap.add_argument("--layout", default="scenarios/stage_default.json",
                    help="конфигурация раскладки сцены")
    args = ap.parse_args(argv)

    layout = load_layout(args.layout)
    client = AdminClient(dry_run=args.dry_run)
    director = Director(layout, client, speed=args.speed, pace=args.follow)
    client.login()
    director.run(args.trace, follow=args.follow)
    sent = len(director.commands)
    dropped = director.chat_dropped
    print(f"[stage] отправлено команд: {sent}" + (f", реплик в чат пропущено лимитом: {dropped}" if dropped else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
