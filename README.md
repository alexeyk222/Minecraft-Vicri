# Вольный город Изумрудск

Многоагентная система для лабораторных работ 1–4 курса «Теория многоагентных систем»: экономика подрядных артелей,
в которой казна раздаёт заказы, артели торгуются за работу и сырьё, а механизмы распределения, разрешения
конфликтов и защиты подключаются и сравниваются в серийных опытах.

Состояние мира живёт в симуляторе на Python; Minecraft (через мод [mob-talk](https://github.com/BigZet/mob-talk))
служит сценой и интерфейсом игрока. Агенты общаются только сообщениями через шину, каждый прогон пишет трассу JSONL
и воспроизводится по сиду.

## Отчёты

| ЛР | Тема | Отчёт | Материалы |
|---|---|---|---|
| 1 | Спецификация и архитектура МАС | [Андреев_lab_1.pdf](reports/lr1/Андреев_lab_1.pdf) | — |
| 2 | Распределение задач и координация | [Андреев_lab_2.pdf](reports/lr2/Андреев_lab_2.pdf) | [видео](reports/lr2/video/lr2.mp4), [воспроизведение](reports/lr2/README.md) |

В каталогах `reports/lrN` — исходник `report.tex`, отчёт в PDF, таблицы прогонов (`data/`) и графики (`fig/`).

## Устройство

```
brain/izumrudsk/
  bus.py, trace.py, world.py, registry.py   шина сообщений, трасса, мир, реестр грамот и эскроу
  agents/                                   магистрат, артели, старосты, купцы, судья, стража
  mechanisms/                               ЛР2: приказная палата, Contract Net, торги Викри, доска, оракул
    conflict/                               ЛР3: переговоры, приоритеты, арбитраж, нормы, репутация, коалиции
    defense/                                ЛР4: печати, полномочия, правдоподобие, контрольные точки, кворум
  adversary/                                ЛР4: сценарии атак S1–S10
  invariants.py, metrics.py                 проверки по трассе и метрики
  llm/                                      HTTP-клиент языковой модели, проверка схемы, кэш, бюджет
  experiments/                              сетки опытов, параллельный прогон, графики
  dashboard/                                веб-панель просмотра прогонов
  stage/                                    режиссёр сцены Minecraft
brain/prompts/                              тексты запросов к языковой модели
brain/scenarios/                            сценарии (fair_scale, fair_small, famine)
docs/                                       концепция, проектирование, сцена
```

Ключевые механизмы (Contract Net, аукционы, венгерский алгоритм, переговоры по Рубинштейну, вектор Шепли,
репутация, кворум) написаны своим кодом, без агентных фреймворков и сторонних решателей. Решение языковой модели
всегда проходит проверку схемы и ограничений в коде; при отказе срабатывает правило.

## Запуск

Нужны Python 3.12 и [uv](https://docs.astral.sh/uv/).

```bash
cd brain
uv sync                                   # ядро — стандартная библиотека; pytest для тестов
uv run pytest                             # тесты

# один прогон: сценарий, механизм, сид, трасса
uv run python -m izumrudsk.sim --scenario scenarios/fair_scale.json --mechanism cnp --seed 1 --trace /tmp/run.jsonl

# серия опытов и графики
uv run python -m izumrudsk.experiments.runner --grid experiments/lr2_e0_baseline.json --workers 8
uv sync --group plots
uv run --group plots python -m izumrudsk.experiments.plots --results ../reports/lr2/data/E0_baseline.csv --out /tmp/fig

# веб-панель
uv run python -m izumrudsk.dashboard --runs experiments/out

# видео ЛР2
uv run --group plots python ../reports/lr2/make_video.py
```

Опыты с языковой моделью читают настройки из `brain/.env` (образец — `brain/.env.example`); ключи в репозиторий
не попадают. Без настроек модели все остальные опыты работают.

Сцена в Minecraft описана в [docs/stage.md](docs/stage.md).
