# ЛР2 «Ярмарка»: воспроизведение серий

Все команды — из каталога `brain/`. Ядро — стандартная библиотека; для графиков нужна группа `plots`
(matplotlib, устанавливается отдельно и в ядро не входит).

```bash
cd brain
uv sync --group plots          # один раз: matplotlib для графиков
uv run pytest -q               # тесты (зелёные, ~3 с)
```

## Полные серии (E0–E5, по 20 сидов, 16 процессов)

```bash
for e in e0_baseline e1_scale e2_load e3_channel e4_silence e5_markup; do
  uv run python -m izumrudsk.experiments.runner --grid experiments/lr2_$e.json --workers 16
done
```

Результаты пишутся в `brain/experiments/out/<ИмяСетки>/results.csv` (строка на прогон) и
`brain/experiments/out/<ИмяСетки>/traces/*.jsonl` (трасса сида 1 базовой точки — по одной на механизм,
задаётся полями `save_traces`/`trace_point` сетки). Копии CSV для отчёта — `reports/lr2/data/<опыт>.csv`.

## E6: LLM-стратегия ставок (вживую, Vertex)

Настройки читаются из `brain/.env` (`IZUM_LLM_PROVIDER`, `IZUM_LLM_MODEL`, `GOOGLE_CLOUD_PROJECT`,
`IZUM_GCLOUD`, `IZUM_LLM_MAX_CALLS` — лимит вызовов на прогон; читается при старте, окружение не
перекрывается). Кэш ответов — `brain/.cache/llm.sqlite` (повторный прогон не ходит в сеть).

```bash
uv run python -m izumrudsk.experiments.runner --grid experiments/lr2_e6_llm.json --workers 8
cp experiments/out/E6_llm/results.csv ../reports/lr2/data/E6_llm.csv
```

Сетка: cnp и vickrey × доля LLM-артелей 0/0.25/0.5 (0/3/6 из 12) × 5 сидов, горизонт 1 сутки
(короткий, чтобы уложиться в бюджет вызовов; ≈60–100 вызовов на LLM-прогон, лимит из окружения — 400).
При сбое доступа ставка падает в правило (truthful), исход фиксируется в `llm_call.check` трассы.

## Графики и таблицы

```bash
uv run --group plots python -m izumrudsk.experiments.plots --results ../reports/lr2/data/E0_baseline.csv \
    --out ../reports/lr2/fig                     # PNG <опыт>_<метрика>.png + summary, 150 dpi
uv run python -m izumrudsk.experiments.plots --results ../reports/lr2/data/E1_scale.csv --table
uv run python -m izumrudsk.experiments.findings --results ../reports/lr2/data/E5_markup.csv \
    --metrics focus_profit,overpay_ratio --x strategies.focus_k --baseline cnp --compare cnp,vickrey
```

Графики: среднее ± 95 % ДИ (t-распределение) по сидам; линии — числовая ось, столбики — механизмы.
`findings` печатает маркдаун-таблицы и парный t-критерий по сидам (формула своя, `plots.paired_t`).

## Опыты

| Сетка | Ось | Механизмы | Сидов |
|---|---|---|---|
| `lr2_e0_baseline.json` | нагрузка 0.5/0.9/1.3 (n=12) | все 6 | 20 |
| `lr2_e1_scale.json` | n = 4…64 при нагрузке 0.9 | все 6 | 20 |
| `lr2_e2_load.json` | множитель потока λ 0.5…3 | все 6 | 20 |
| `lr2_e3_channel.json` | p_loss {0, 0.05, 0.2} × задержка ×{1, 3} | все 6 | 20 |
| `lr2_e4_silence.json` | окно молчания магистрата | все 6 | 20 |
| `lr2_e5_markup.json` | ставка фокусной артели: 0/0.1/0.2/0.4/0.8/`risk` × λ 1.0/0.4 | cnp, vickrey | 20 |
| `lr2_e6_llm.json` | доля LLM-артелей 0/3/6 из 12 | cnp, vickrey | 5 |

Выводы по сериям — в отчёте `Андреев_lab_2.pdf`; данные сверяются с `reports/lr2/data/*.csv`.
