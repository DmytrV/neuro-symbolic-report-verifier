# Запуск на ноутбуці (Mac) — від нуля до готового демо

Час: ≈ 10 хвилин. Потрібні інтернет і термінал.

## 1. Інструменти

```bash
xcode-select --install 2>/dev/null || true          # git (якщо ще немає)
curl -LsSf https://astral.sh/uv/install.sh | sh     # uv — ставить Python 3.12 сам
exec $SHELL -l                                       # перезапустити оболонку, щоб з'явився uv
```

## 2. Код

```bash
cd ~ && git clone https://github.com/DmytrV/neuro-symbolic-report-verifier.git verifier
cd ~/verifier && uv sync
```

## 3. Ключі (`.env`)

Варіант А — скопіювати готовий `.env` з Mac mini (найшвидше; у файлі секрети — копіюй лише своїми каналами):
```bash
scp mini:/Users/Shared/Projects/diploma-uni/verifier/.env ~/verifier/.env
```
Варіант Б — пройти майстер: `./scripts/setup-demo.sh` (ключ OpenRouter, Gmail, мітки).

## 4. Самоперевірка і підготовка

```bash
uv run verifier gen            # документи демо (акти, рахунки, звіти)
uv run verifier prepare-demo   # стартовий стан: 3 звіти + пакет Reddit (≈ 20 с, ≈ $0,04)
uv run verifier doctor         # має показати 5 × ✓ і «Усе готово до демо»
```

## 5. Перед виступом

Далі — за [`../../docs/demo-scenario.md`](../../docs/demo-scenario.md) (у проєкті підготовки до захисту): три вікна термінала —
`GMAIL_POLL_SECONDS=5 uv run verifier watch`, `uv run verifier dashboard` (http://localhost:8501), вільне для команд.

## Якщо щось не так

| Симптом | Що зробити |
|---|---|
| `uv: command not found` | `exec $SHELL -l` або відкрити новий термінал |
| doctor: ✗ OpenRouter | перевірити ключ у `.env`, залишок ліміту на openrouter.ai |
| doctor: ✗ Gmail | пароль застосунку в `.env` без пробілів; три мітки в Gmail |
| doctor: ✗ Шрифти | на Mac Arial є завжди; на іншій ОС — змінити шлях у `demo_data._fonts` |
| Дашборд не відкривається | порт 8501 зайнятий: `lsof -i :8501`, закрити старий процес |
