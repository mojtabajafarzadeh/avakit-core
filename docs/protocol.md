# Engine Protocol v1

مشخصات کامل ارتباط host و sidecarها (هسته‌های STT، TTS، Denoise، OCR).

## ۱. انتقال و محدوده
- ارتباط فقط روی **stdin/stdout** پروسه هسته.
- **stderr** فقط برای لاگ است و هرگز به عنوان پیام پروتکل خوانده نمی‌شود.
- هر پیام یک `frame` است.
- پروسه هسته با spawn توسط Host شروع می‌شود و پس از پیام `shutdown` (یا EOF روی stdin) خارج می‌شود.

## ۲. Framing

هر frame:

```
┌─────────────────────┬─────────────────────┬──────────────────────────┬────────────────────┐
│ header_len: u32 LE │ payload_len: u32 LE│ header: UTF-8 JSON     │ payload: bytes    │
│ (4 bytes)           │ (4 bytes)           │ (header_len bytes)     │ (payload_len bytes)│
└─────────────────────┴─────────────────────┴──────────────────────────┴────────────────────┘
```

قواعد:
- `header` یک شیء JSON (UTF-8) کوچک با فیلد `type` (رشته) و فیلدهای کنترلی (job_id، نوع، شماره chunk و…) است.
- **متن، `segments` و `lines` در header نمی‌آیند.** این داده‌ها در `payload` به صورت **JSON با UTF-8** قرار می‌گیرند:
  - `text_in` → payload: `{"text": "..."}`
  - `partial` → payload: `{"committed": "...", "provisional": "..."}`
  - `result` → payload: `{"text": "...", "segments": [...], "lines": [...], "meta": {...}}` (فیلدها اختیاری)
  - صوت (`audio_in` / `audio_out`) → payload خام **PCM f32 LE mono**
- `payload_len == 0` یعنی payload نداریم.
- **سقف هدر**: 64KB = 65,536 بایت (`MAX_HEADER_BYTES`).
- **سقف payload**: 8MB = 8,388,608 بایت (`MAX_PAYLOAD_BYTES`) برای هر frame.
- JSON payload با UTF-8 بدون BOM نوشته می‌شود؛ خواننده هم UTF-8 خام و هم `\uXXXX` را می‌پذیرد.
- ترتیب بایت همه عددهای header/payload: little-endian.
- رفرنس پیاده‌سازی: `crates/engine-protocol/src/frame.rs` (`read_frame`, `write_frame`).
- هر آستانه‌ای که نقض شود: `protocol_error` و بستن اتصال/پروسه.

### مثال بایت‌به‌بایت: `hello` از echo
هدر JSON (59 بایت):
```
{"type":"hello","protocol":1,"id":"echo","version":"0.1.0"}
```
frame کامل (67 بایت):
```
3b 00 00 00 00 00 00 00 7b 22 74 79 70 65 22 3a 22 68 65 6c 6c 6f 22 2c 22 70 72 6f
74 6f 63 6f 6c 22 3a 31 2c 22 69 64 22 3a 22 65 63 68 6f 22 2c 22 76 65 72 73 69 6f 6e 22
3a 22 30 2e 31 2e 30 22 7d
```
- `3b 00 00 00` = 59 (`header_len`)
- `00 00 00 00` = 0 (`payload_len`)
- 59 بایت JSON

### مثال `audio_in` با payload
هدر 110 بایت:
```json
{"type":"audio_in","job_id":"3f0c9a52-7d2e-4a1b-9c1a-0e6d2f4b8a11","rate":16000,"channels":1,"format":"f32le"}
```
با 800 نمونه PCM f32 (3,200 بایت): `header_len = 110` (`6e 00 00 00`)، `payload_len = 3200` (`80 0c 00 00`) و سپس 3,200 بایت f32 LE.

### مثال `text_in` با payload JSON
- header (78 بایت): `{"type":"text_in","job_id":"3f0c9a52-7d2e-4a1b-9c1a-0e6d2f4b8a11","lang":"fa"}`
- payload: `{"text":"سلام دنیا"}` (UTF-8، 28 بایت)

## ۳. نوع پیام‌ها

### ۳.۱ host → engine
| type | فیلدهای header | payload |
|---|---|---|
| `load` | `model_id: string`, `model_dir: string`, `params: object` | — |
| `start` | `job_id: string`, `params: object` | — |
| `audio_in` | `job_id: string`, `rate: u32`, `channels: u32`, `format: "f32le"` | PCM f32 LE |
| `text_in` | `job_id: string`, `lang?: string` | JSON UTF-8: `{"text": string}` |
| `file_in` | `job_id: string`, `path: string`, `mime?: string` | — |
| `end` | `job_id: string` | — |
| `cancel` | `job_id: string` | — |
| `shutdown` | — | — |

- `text_in` را می‌توان چند بار برای یک job فرستاد؛ هسته `text` هر payload را به ترتیب به هم می‌چسباند و هر payload ≤ 8MB است (بخش ۳.۵).
- `audio_in` برای هر frame ≤ 100ms صوت (16kHz: ≤ 1,600 نمونه = 6,400 بایت؛ 24kHz: ≤ 2,400 نمونه = 9,600 بایت) فرستاده می‌شود تا سقف 8MB هیچ‌گاه به آن نرسد و latency پایین بماند.

### ۳.۲ engine → host
| type | فیلدهای header | payload | پایانی job؟ |
|---|---|---|---|
| `hello` | `protocol: u32` (=1), `id: string`, `version: string` | — | — |
| `ready` | `output_rate?: u32`, `sample_rate?: u32`, `model_id?: string` | — | — |
| `partial` | `job_id: string` | JSON UTF-8: `{"committed": string, "provisional": string}` | — |
| `audio_out` | `job_id: string`, `rate: u32`, `channels: u32`, `format: "f32le"` | PCM f32 LE | — |
| `result` | `job_id: string`, `chunk?: u32` (پیش‌فرض 0), `final?: bool` (پیش‌فرض true) | JSON UTF-8 (بخش ۳.۳) | — |
| `progress` | `job_id: string`, `fraction: f32` (0..1), `current_ms?: u64`, `total_ms?: u64`, `message?: string` | — | — |
| `done` | `job_id: string` | — | **بله** — پایان موفق |
| `cancelled` | `job_id: string` | — | **بله** — پایان به‌دلیل لغو |
| `error` | `job_id: string\|null`, `code: string`, `message: string`, `fatal?: bool` | — | **بله** برای آن job (اگر `job_id` دارد) |

توضیح‌ها:
- `hello` باید اولین پیام هر هسته پس از spawn باشد (به‌جز لاگ روی stderr).
- `ready` پاسخ به `load` است. برای TTS `output_rate` = 24000؛ برای Denoise نرخ خروجی از sherpa-onnx (`denoiser.sample_rate()`) گرفته می‌شود؛ STT خروجی صوتی ندارد و `output_rate` نمی‌فرستد.
- `audio_out` جایگزین `audio` خروجی است تا با `audio_in` هم‌نام نباشد.
- `error` با `fatal: true` یعنی هسته قابل ادامه نیست (host restart می‌کند)؛ با `false` خطای همان job است و پروسه زنده می‌ماند.
- فیلد `id` و `version` در `hello` باید با `id` و `version` در `engine.json` برابر باشند.

### ۳.۳ payload نتیجه (`result`)
payload یک شیء JSON UTF-8 با این فیلدهای اختیاری است:
```json
{
  "text": "متن کامل یا بخشی از آن",
  "segments": [{"start": 0.0, "end": 1.2, "text": "..."}],
  "lines": [{"box": [10.0, 20.0, 300.0, 60.0], "text": "...", "confidence": 0.93, "detector": "det_main.onnx"}],
  "meta": {}
}
```
- STT: `text` + `segments` (`segments[].start/end` ثانیه).
- OCR: `text` + `lines` (`box = [x0, y0, x1, y1]` پیکسل تصویر ورودی، `confidence` 0..1، `detector` نام فایل detector).
- TTS و Denoise: `meta` (مثلاً `{"sample_rate": 24000}`) و در صورت نیاز `text` (متن ورودی).
- `meta` فقط در آخرین قطعه (`final: true`) قرار می‌گیرد.

**قاعده chunk برای نتیجه بزرگ‌تر از 8MB:**
1. اگر JSON کامل payload ≤ `MAX_PAYLOAD_BYTES` (8,388,608 بایت) است: یک frame با `chunk: 0, final: true` (یا حذف هر دو فیلد چون پیش‌فرض‌ها همین‌اند).
2. اگر بزرگ‌تر است: هسته آن را به چند پیام `result` با payloadهای مستقل و کامل JSON (همان شکل بالا) تقسیم می‌کند:
   - هر payload ≤ 8,388,608 بایت.
   - `chunk` از 0 به ترتیب، پیوسته و بدون تکرار؛ `final` فقط در آخرین قطعه `true` است.
   - `text` می‌تواند بین قطعه‌ها شکسته شود فقط روی مرز کاراکتر UTF-8؛ الحاق `text` قطعه‌ها به ترتیب = متن کامل.
   - آیتم‌های `segments` و `lines` هرگز بین دو قطعه شکسته نمی‌شوند؛ الحاق آرایه‌ها به ترتیب = فهرست کامل.
   - `meta` فقط در آخرین قطعه.
   - استراتژی تقسیم اجباری نیست (مثلاً پر کردن هر قطعه تا نزدیک 8MB با افزودن آیتم‌های بعدی یا بخشی از `text`).
3. host قطعه‌ها را تا رسیدن `final: true` جمع می‌کند و نتیجه کامل را فقط پس از آن به UI می‌دهد. `done` فقط بعد از ارسال آخرین قطعه مجاز است.
4. ترتیب/پیوستگی نامعتبر (chunk تکراری، جا افتاده، chunk بدون `final: true` پیش از `done`، یا payload بیش از سقف) → `protocol_error` و پایان job با `error`.

### ۳.۴ معنای `partial` (متن قطعی و موقت)
payload `partial` شامل دو فیلد است:
```json
{"committed": "", "provisional": ""}
```
- **`committed` (قطعی، افزایشی / append):** دنباله متن جدیدی که قطعی شده است. host آن را به انتهای متن قطعی قبلی می‌چسباند و هرگز جایگزین یا حذف نمی‌کند.
- **`provisional` (موقت، جایگزین‌شونده):** کل متن موقتی که بعد از متن قطعی آمده است. هر `partial` جدید جایگزین `provisional` قبلی می‌شود (اگر رشته خالی باشد، متن موقت فعلی خالی است).
- UI متن لحظه‌ای را به صورت `accumulated_committed + provisional` نمایش می‌دهد (بدون اضافه کردن فاصله).
- **قاعده فاصله و کلمه:** هسته همان قاعده کلمات tinyasr (`Word.join`) را اعمال می‌کند: بین کلمه‌ها فاصله می‌گذارد مگر `join == true`، و اگر متن قطعی قبلی غیرخالی است و کلمه بعدی به فاصله نیاز دارد، فاصله ابتدایی را هم داخل `committed` یا `provisional` قرار می‌دهد. بنابراین الحاق ساده رشته‌ها در host متن درست را می‌سازد.
- `partial` برای STT است؛ هسته‌های TTS/Denoise/OCR لازم نیست `partial` بفرستند (TTS می‌تواند برای progress از `progress` و `audio_out` استفاده کند).
- در پایان job، `result.text` متن نهایی کامل است (نه دنباله).

**نگاشت رویدادهای tinyasr (vendor VoxaLocal commit `8d642644`) به `partial`:**

| رویداد tinyasr | پیام پروتکل |
|---|---|
| `Event::Partial { open, tail }` | `partial` با `committed = ""` و `provisional = words(open) + words(tail)` — جایگزین `provisional` قبلی |
| `Event::Commit(words)` | `partial` با `committed = متن جدید کلمات قطعی (با قاعده join/فاصله)` و `provisional = ""` — افزایشی |
| `Event::Language(lang)` | اختیاری: `progress` با `message: "language:<lang>"` |
| `Event::Eou { at, p }` | اختیاری: `progress` با `message: "eou"` یا نادیده |

نمونه گام‌به‌گام (کلمات `سلام`، `دنیا`، `چطوری` همگی `join=false`):
1. `Partial { open: [سلام], tail: [] }`
   → `{"committed":"","provisional":"سلام"}` — UI: `سلام`
2. `Partial { open: [سلام, دنیا], tail: [چطوری] }`
   → `{"committed":"","provisional":"سلام دنیا چطوری"}` — جایگزین قبلی؛ UI: `سلام دنیا چطوری`
3. `Commit([سلام, دنیا])`
   → `{"committed":"سلام دنیا","provisional":""}` — متن قطعی تجمعی: `سلام دنیا`؛ UI: `سلام دنیا`
4. `Partial { open: [], tail: [چطوری] }`
   → `{"committed":"","provisional":" چطوری"}` — فاصله ابتدایی چون بعد از متن قطعی آمده؛ UI: `سلام دنیا چطوری`
5. `Commit([چطوری])`
   → `{"committed":" چطوری","provisional":""}` — متن قطعی تجمعی: `سلام دنیا چطوری`
6. `result` → `{"text":"سلام دنیا چطوری","segments":[...]}`

### ۳.۵ سقف متن در `text_in` و `partial`
- `text_in`: اگر متن ارسالی برای یک payload بیش از 8MB است، host متن را روی مرز کاراکتر UTF-8 به چند frame `text_in` با payload `{"text": "..."}` تقسیم می‌کند؛ هسته به ترتیب می‌چسباند.
- `partial`: هر payload باید ≤ 8MB باشد. متن موقت (یک جمله باز) در عمل کوچک‌تر است؛ متن قطعی با مکانیزم افزایشی `committed` منتقل می‌شود و محدود به یک frame نیست.
- `result`: قاعده chunk در بخش ۳.۳.

## ۴. State Machine

```
Starting
  ├─ hello (protocol=1, id و version مطابق manifest) ─▶ Ready
  └─ no hello in 10s / protocol mismatch ─▶ Failed

Ready
  ├─ load ─▶ Loading
  └─ shutdown / EOF ─▶ Exited (exit code 0)

Loading
  ├─ ready ─▶ Loaded
  └─ load timeout (60s) / error(fatal:true) ─▶ Failed

Loaded (بیکار)
  ├─ start(job_id) ─▶ Running
  ├─ load ─▶ Loading
  └─ shutdown / EOF ─▶ Exited

Running
  ├─ end ─▶ Finishing
  ├─ cancel ─▶ Cancelling
  ├─ error(fatal:false) ─▶ Loaded         [پایانی job: error]
  └─ error(fatal:true)  ─▶ Failed         [پایانی job: error]

Finishing
  ├─ result* (chunk 0..n-1) → result(final:true) → done ─▶ Loaded   [پایانی job: done]
  ├─ cancel ─▶ Cancelling
  ├─ error(fatal:false) ─▶ Loaded         [پایانی job: error]
  └─ error(fatal:true)  ─▶ Failed         [پایانی job: error]

Cancelling
  ├─ cancelled ─▶ Loaded                  [پایانی job: cancelled]
  ├─ done ─▶ Loaded                       [پایانی job: done — race: job پیش از رسیدن cancel تمام شد]
  ├─ error(fatal:false) ─▶ Loaded         [پایانی job: error — شامل race: job پیش از cancel خطا داد]
  └─ error(fatal:true)  ─▶ Failed         [پایانی job: error]

هر حالت ── shutdown / EOF ─▶ Exited (exit code 0)
هر حالت ── crash (exit غیرعادی) ─▶ Supervisor: یک restart خودکار؛ اگر تکرار شد error به UI
```

قواعد:
- **هر job دقیقاً یک پیام پایانی دارد** و فقط یکی از این سه است: `done`، `cancelled`، یا `error` (با `job_id`).
  - `done`: job با موفقیت تمام شد و همه `result`هایش (تا `final: true`) ارسال شده‌اند.
  - `cancelled`: job به‌دلیل `cancel` متوقف شد.
  - `error`: خطا رخ داد (`code` و `message` مشخص).
- پس از پیام پایانی، هسته نباید هیچ پیام دیگری (`partial`، `audio_out`، `progress`، `result`، و پیام پایانی دیگر) برای همان `job_id` بفرستد.
- **`cancel` برای job فعال:**
  - اگر job فعال است: هسته کار را متوقف می‌کند، منابع job را آزاد می‌کند و دقیقاً یک `cancelled` می‌فرستد و به Loaded برمی‌گردد. هسته پس از دریافت `cancel` عمداً `done` نمی‌فرستد.
  - **استثنای race:** ممکن است job درست پیش از رسیدن `cancel` تمام شده باشد. در این صورت پیام پایانیِ از پیش تعیین‌شده (`done` یا `error`) همان پیام پایانی یکتای job است و هسته پس از آن هیچ `cancelled` یا پیام دیگری برای همان `job_id` نمی‌فرستد؛ `cancel` بی‌صدا نادیده گرفته می‌شود (بند بعد).
  - host پس از ارسال `cancel` دیگر ورودی جدید برای همان job نمی‌فرستد و حداکثر ۵ ثانیه منتظر پیام پایانی می‌ماند. اگر پایانی‌ای که می‌رسد `cancelled` باشد، job با وضعیت `cancelled` بسته می‌شود؛ **اگر `done` یا `error` باشد آن را می‌پذیرد و همان را وضعیت نهایی job قرار می‌دهد** (پایانی دوم ساخته نمی‌شود). اگر در ۵ ثانیه هیچ پیامی نرسید: پروسه kill و restart می‌شود و host خودش job را با `error` و `code: "timeout"` پایانی می‌کند (باز هم دقیقاً یک پایانی).
- **`cancel` برای job تمام‌شده یا ناشناخته:**
  - هسته `cancel` را **بی‌صدا نادیده می‌گیرد**: هیچ پیام پروتکلی (نه `cancelled`، نه `error`، نه پیام دیگر) نمی‌فرستد و وضعیت هسته تغییر نمی‌کند. فقط یک خط لاگ روی **stderr** می‌نویسد (مثلاً `cancel ignored: job-1 unknown or already finished`).
  - دلیل: job تمام‌شده پیش‌تر پیام پایانی یکتای خود را دارد و «هر job دقیقاً یک پیام پایانی دارد» نباید با `error`/`invalid_state` نقض شود.
  - host نیز `cancel` را فقط برای jobهایی می‌فرستد که هنوز پایانی ندارند؛ اگر با این حال cancel برای job پایانی‌شده یا ناشناخته فرستاده شود و پیام `cancelled` یا `error` با همان `job_id` برسد و job از قبل پایانی شده باشد، host آن پیام را بی‌صدا نادیده می‌گیرد (فقط log).
- `load` فقط در حالت Ready/Loaded مجاز است؛ بارگذاری مجدد مدل جدید یک `load` جدید است (unload ضمنی؛ فقط وقتی job فعال نیست).
- در حالت Loaded چند job متوالی می‌توان اجرا کرد (یکی در هر زمان برای هر هسته؛ host صف می‌سازد).
- `shutdown` در هر حالتی پذیرفته می‌شود؛ هسته باید با کد خروج 0 خارج شود. host پس از ۳ ثانیه kill می‌کند.
- EOF روی stdin = درخواست خروج.
- پیام نامعتبر برای نوع/حالت فعلی → `error` با `code: "invalid_state"` و `fatal: false` (برای همان job اگر دارد) یا `fatal: true` اگر ساختار پروتکل خراب است.
- Job هم‌زمان: هر هسته در هر لحظه فقط یک job فعال دارد؛ `start` در حالت غیر Loaded پذیرفته نمی‌شود (`error` با `code: "busy"` و `job_id` جدید، `fatal: false`).

## ۵. مدل هم‌روندی (host و engine-sdk)

هدف: خواندن و نوشتن پیام‌ها هرگز روی پردازش سنگین قفل نشوند و `cancel` در هر شرایطی به سرعت خوانده شود.

### ۵.۱ در host (`Supervisor` روی asyncio)

host یک event loop asyncio است (FastAPI/Uvicorn). برای هر هسته یک پروسه و یک `asyncio.Lock` (`engine_lock(engine_id)`) وجود دارد که `load`، `run_job`، `kill` و `shutdown` روی همان هسته را سریال می‌کند (هر هسته در هر لحظه یک job فعال دارد، بخش ۴). مدل هم‌روندی:

1. **نوشتن (stdin)**: هر `send` یک frame را کامل می‌نویسد و سپس با مهلت `SEND_TIMEOUT = 5s` منتظر `drain()` می‌ماند. `send_inputs` یک تسک جدا در همان loop است که ورودی‌ها را پشت سر هم می‌فرستد و در پایان `end`:
   - `audio_in` به فریم‌های ≤ ۱۰۰ms شکسته می‌شود (بخش ۳.۱)؛
   - `text_in` بزرگ‌تر از ۸MB روی مرز کاراکتر UTF-8 به چند frame تقسیم می‌شود (بخش ۳.۵)؛
   - ورودی زنده (میکروفون) از یک `asyncio.Queue` با backpressure خوانده می‌شود. اگر ارسال یک frame بیش از `SEND_TIMEOUT` طول بکشد، `overflow` اعلام می‌شود، تسک ورودی تمام می‌شود و job با `error` و `code: "audio_overflow"` پایانی می‌یابد (متن partial از دست نمی‌رود). frame timeoutشده دوباره فرستاده نمی‌شود؛ اگر هسته تا پایان مهلت `CANCEL_TIMEOUT` پایانی نفرستد، پروسه بسته (kill) می‌شود تا خواندن معلقی روی پروسهٔ reuseشده نماند.
2. **خواندن (stdout)**: حلقه `_run_job` یک `recv` پایدار (یک تسک `read_frame`) دارد و با `asyncio.wait` هم‌زمان روی سه چیز منتظر می‌ماند: فریم بعدی هسته، پایان/خطای تسک ورودی، و `cancel_event` (یا `overflow`). `read_frame` هرگز وسط frame cancel نمی‌شود؛ فقط `timeout` می‌خورد تا ترتیب frameها نشکند.
3. **اولویت `cancel`**: به‌محض `cancel_event.set()` حلقه بدون انتظار برای frame بعدی بیدار می‌شود، `cancel` را می‌فرستد و `cancel_deadline = now + CANCEL_TIMEOUT_S` (۵ ثانیه) را روی همان انتظار اعمال می‌کند. اگر هسته تا پایان مهلت پیام پایانی نفرستد، پروسه kill (و در صورت نیاز restart) می‌شود و job با `timeout` پایانی می‌یابد. `cancel` پس از حداکثر یک frame در حال نوشتن به stdin می‌رسد، چون ارسال ورودی و cancel در همان loop و بدون بلوکه‌شدن پیش می‌روند.
4. **خطای تسک ورودی**: اگر ارسال ورودی شکست بخورد (pipe بسته، frame خیلی بزرگ و…)، خطا در همان حلقه خواندن دیده می‌شود، هسته بسته می‌شود تا job بعدی از پروسه سالم شروع کند و job با `error`/`protocol_error` پایانی می‌یابد؛ هیچ‌گاه منتظر پاسخ هسته‌ای که دیگر نمی‌آید نمی‌ماند.
5. **stderr**: یک تسک خطوط لاگ هسته را به `<data_dir>/logs/engine-<id>.log` می‌نویسد.
6. **خواندن خروجی هرگز منتظر UI نیست**: رویدادها در صف‌های asyncio (`EventHub`) push می‌شوند؛ کندی مرورگر فقط صف را پر می‌کند و به هسته فشار نمی‌آورد (فشار فقط از طریق پر شدن pipe stdout منتقل می‌شود). کارهای سنگین (decode/resample صوت، encode WAV، hash مدل‌ها، رندر PDF، ذخیره artifact، نوشتن upload) با `asyncio.to_thread` بیرون از event loop اجرا می‌شوند.

نکته: کانال‌های جداگانه `control_tx`/`data_tx` که در طراحی اولیه برای host در نظر گرفته شده بود در پیاده‌سازی فعلی وجود ندارد؛ به‌جای آن‌ها تکه‌بندی ورودی + مهلت `send` + بیدارشدن روی `cancel_event` همان تضمین‌ها را می‌دهند (هیچ پیام داده‌ای خاموش drop نمی‌شود).

### ۵.۲ در engine-sdk (`crates/engine-sdk`)
`engine_sdk::run(engine)` دو thread کمکی و یک thread اصلی می‌سازد:
1. **thread اصلی = inference/state machine**: تنها جایی که callbackهای `Engine` اجرا می‌شوند. از کانال bounded `in_rx` (ظرفیت 256 frame) ورودی می‌گیرد؛ هیچ‌گاه مستقیم stdin را نمی‌خواند.
2. **reader**: تنها مالک stdin؛ فریم‌ها را می‌خواند و:
   - پیام `cancel`: بلافاصله `cancel_flag` (AtomicBool) مربوط به job فعلی را `true` می‌کند و یک سیگنال کنترلی به inference می‌دهد؛
   - `shutdown` یا EOF: سیگنال خروج می‌دهد؛
   - بقیه پیام‌ها: در `in_tx` قرار می‌دهد (در صورت پر بودن، reader منتظر می‌ماند و فشار از طریق pipe به host منتقل می‌شود؛ host هم ورودی را تکه‌تکه و با مهلت `SEND_TIMEOUT` می‌فرستد). این انتظار فقط وقتی رخ می‌دهد که هسته از host عقب باشد و چون host پس از `cancel` دیگر داده نمی‌فرستد، `cancel` خیلی کند نمی‌شود.
3. **writer**: تنها مالک stdout؛ از کانال bounded `out_tx` (ظرفیت 256 frame) فریم‌ها را serialize و می‌نویسد.

رفتار وقتی channel پر است (engine → host):
- inference thread هرگز پیام داده‌ای را drop نمی‌کند. برای پیام‌های جریانی (`partial`، `audio_out`، `progress`) از `send_timeout(frame, 50ms)` در حلقه استفاده می‌کند و بین هر تلاش `ctx.is_cancelled()` را چک می‌کند: اگر `cancel` آمده باشد، ارسال جریانی را متوقف کرده و مستقیم به مسیر `cancelled` می‌رود.
- برای پیام‌های `result` و پیام‌های پایانی (`done`، `cancelled`، `error`) از blocking send استفاده می‌شود (host reader همیشه در حال خواندن است؛ اگر خط pipe بشکند، پروسه خارج می‌شود).
- در نتیجه، اگر host کند باشد، inference کند می‌شود (backpressure) ولی داده از دست نمی‌رود و cancel همچنان کار می‌کند.

**خواندن `cancel` حین پردازش:**
- inference thread در هر مرز واحد پردازش `ctx.is_cancelled()` را چک می‌کند: در STT هر chunk صوتی/کلمه، در TTS هر جمله/چانک، در Denoise هر chunk، در OCR هر دسته خط/خط. پیاده‌سازی `Engine` باید با `is_cancelled() == true` از callback برگردد.
- SDK پس از برگشت callback، اگر job لغو شده باشد، پیام‌های ورودی باقی‌مانده همان `job_id` را دور می‌ریزد، `cancelled` می‌فرستد و به Loaded برمی‌گردد. هر `error` با `job_id` نیز پایانی همان job است و job بسته می‌شود؛ ورودی‌های باقی‌ماندهٔ آن job بی‌صدا حذف می‌شوند تا `start` بعدی `busy` نگیرد.
- مهلت: هسته باید در حداکثر ۵ ثانیه `cancelled` بفرستد؛ در غیر این صورت host پروسه را kill و restart می‌کند و job را با `error`/`timeout` پایانی می‌کند.

## ۶. کدهای خطا (`error.code`)

| کد | معنا |
|---|---|
| `protocol_error` | frame خراب، header_len/payload_len بیش از سقف، JSON نامعتبر، فیلد اجباری نبود، chunk نتیجه نامعتبر |
| `protocol_mismatch` | `hello.protocol` ناسازگار با 1 (host) |
| `unknown_type` | type پیام ناشناخته |
| `invalid_state` | پیام در حالت نامناسب (مثلاً `load` در Starting). توجه: `cancel` برای job تمام‌شده یا ناشناخته خطا نیست؛ بی‌صدا نادیده گرفته می‌شود (بخش ۴) |
| `model_not_found` | `model_id`/`model_dir` موجود نیست یا فایل مدل ناقص است |
| `model_load_failed` | خطا در بارگذاری مدل |
| `invalid_input` | ورودی نامعتبر (مثلاً متن خالی، صدای ناقص، تصویر خراب) |
| `busy` | job دیگری در حال اجراست |
| `audio_overflow` | فقط host: بلوک صوتی از بافر ضبط ضبط جا نشد و نمونه از دست رفت |
| `engine_crashed` | فقط host به UI می‌دهد: پروسه هسته در حین job از بین رفت |
| `timeout` | مهلت عملیات تمام شد (load 60s، hello 10s، cancel 5s، send 5s) |
| `unsupported` | هسته این قابلیت را ندارد |
| `internal` | خطای پیش‌بینی‌نشده در هسته |

`cancelled` کد خطا نیست؛ یک پیام پایانی جدا است (بخش ۳.۲).

## ۷. زمان‌بندی‌ها و سقف‌ها

| مورد | مقدار |
|---|---|
| `PROTOCOL_VERSION` | `1` |
| `MAX_HEADER_BYTES` | 65,536 (64KB) |
| `MAX_PAYLOAD_BYTES` | 8,388,608 (8MB) |
| مهلت `hello` پس از spawn | 10 ثانیه (پیش‌فرض) |
| مهلت `load` → `ready` | 60 ثانیه |
| مهلت `cancel` → پیام پایانی | 5 ثانیه، سپس kill و restart و `error`/`timeout` |
| مهلت `send` (هر frame) | 5 ثانیه (`SEND_TIMEOUT`)؛ در ورودی زنده به `audio_overflow` منجر می‌شود |
| مهلت `shutdown` → exit | 3 ثانیه، سپس kill |
| ظرفیت `in_tx`/`out_tx` (engine-sdk) | 256 frame (bounded) |
| ظرفیت `control_tx` (engine-sdk) | 16 frame |
| فاصله بررسی cancel در حلقه ارسال استریم | 50 میلی‌ثانیه |
| بلوک ضبط میکروفون (مرورگر) | 1024 نمونه در AudioWorklet، سپس ریسمپل به نرخ هسته و ارسال فوری روی WebSocket |
| restart خودکار پس از crash | یک بار؛ اگر دوباره شکست خورد خطای `engine_crashed` |
| unload هسته بیکار | 5 دقیقه (کارت ۱۸) |

## ۸. نسخه‌بندی
- `hello.protocol` و `engine.json.protocol` هر دو `1` هستند.
- اگر host با `protocol` ناسازگار مواجه شود: پروسه terminate و خطای `protocol_mismatch` به UI.
- افزودن فیلدهای اختیاری جدید در پیام‌های موجود سازگار است؛ هسته و host باید فیلدهای ناشناخته را نادیده بگیرند (forward-compatible). تغییر معنای فیلد یا اجباری کردن فیلد جدید = نسخه ۲.
- `engine.json.protocol` باید با `hello.protocol` برابر باشد.

## ۹. مثال کامل یک جلسه STT

```
# host spawns engine-tinyasr (لینوکس: ~/.local/share/avakit/engines/tinyasr/engine-tinyasr)
E→H  {"type":"hello","protocol":1,"id":"tinyasr","version":"0.1.0"}
H→E  {"type":"load","model_id":"en-fa","model_dir":"/home/u/.local/share/avakit/models/tinyasr/en-fa","params":{"threads":4}}
E→H  {"type":"ready"}
H→E  {"type":"start","job_id":"job-1","params":{"language":"fa","beam":4}}
H→E  {"type":"audio_in","job_id":"job-1","rate":16000,"channels":1,"format":"f32le"}   [payload: 960 samples f32]
E→H  {"type":"partial","job_id":"job-1"}   [payload: {"committed":"","provisional":"سلام"}]
E→H  {"type":"partial","job_id":"job-1"}   [payload: {"committed":"سلام","provisional":" دنیا"}]
E→H  {"type":"partial","job_id":"job-1"}   [payload: {"committed":"سلام","provisional":" دنیا!"}]
E→H  {"type":"partial","job_id":"job-1"}   [payload: {"committed":" دنیا!","provisional":""}]
H→E  {"type":"end","job_id":"job-1"}
E→H  {"type":"result","job_id":"job-1","chunk":0,"final":true}   [payload: {"text":"سلام دنیا!","segments":[{"start":0.0,"end":1.2,"text":"سلام دنیا!"}],"meta":{"language":"fa"}}]
E→H  {"type":"done","job_id":"job-1"}
H→E  {"type":"shutdown"}
# engine exits 0
```

## ۱۰. مثال کامل یک جلسه OCR (یک صفحه)

```
E→H  {"type":"hello","protocol":1,"id":"bina","version":"0.1.0"}
H→E  {"type":"load","model_id":"microscopy","model_dir":"/home/u/.local/share/avakit/models/bina/microscopy","params":{"threads":4,"reader":"reader.onnx"}}
E→H  {"type":"ready"}
H→E  {"type":"start","job_id":"job-2-p001","params":{"single":false}}
H→E  {"type":"file_in","job_id":"job-2-p001","path":"/home/u/.local/share/avakit/artifacts/job-2/page-001.png","mime":"image/png"}
H→E  {"type":"end","job_id":"job-2-p001"}
E→H  {"type":"progress","job_id":"job-2-p001","fraction":1.0}
E→H  {"type":"result","job_id":"job-2-p001","chunk":0,"final":true}   [payload: {"text":"...","lines":[{"box":[10.0,20.0,300.0,60.0],"text":"...","confidence":0.93,"detector":"det_main.onnx"}]}]
E→H  {"type":"done","job_id":"job-2-p001"}
```

برای یک PDF دوصفحه‌ای، host پایتون صفحه‌ها را با `pypdfium2` در 200 DPI رندر می‌کند و دو job جدا می‌فرستد: `job-2-p001` و `job-2-p002`. تجمیع نتیجه در host انجام می‌شود (`docs/architecture.md` §۶.۳).

## ۱۱. مثال جلسه TTS (streaming)

```
E→H  {"type":"hello","protocol":1,"id":"pokka","version":"0.1.0"}
H→E  {"type":"load","model_id":"pokka-mini-q8","model_dir":"...","params":{"threads":4}}
E→H  {"type":"ready","output_rate":24000}
H→E  {"type":"start","job_id":"job-3","params":{"lang":"fa","voice":"fa","temp":0.25}}
H→E  {"type":"text_in","job_id":"job-3","lang":"fa"}   [payload: {"text":"سلام دنیا، این یک نمونه است."}]
H→E  {"type":"end","job_id":"job-3"}
E→H  {"type":"audio_out","job_id":"job-3","rate":24000,"channels":1,"format":"f32le"}   [payload: 1920 samples f32]
E→H  {"type":"audio_out","job_id":"job-3","rate":24000,"channels":1,"format":"f32le"}   [payload: 1920 samples f32]
E→H  {"type":"result","job_id":"job-3","chunk":0,"final":true}   [payload: {"text":"سلام دنیا، این یک نمونه است.","meta":{"sample_rate":24000}}]
E→H  {"type":"done","job_id":"job-3"}
```

## ۱۲. مثال جلسه Denoise (فایل کامل یا streaming)

```
E→H  {"type":"hello","protocol":1,"id":"dpdfnet","version":"0.1.0"}
H→E  {"type":"load","model_id":"baseline-t1-fp32","model_dir":"...","params":{"threads":4,"attenuation_limit_db":12.0}}
E→H  {"type":"ready","output_rate":16000}
H→E  {"type":"start","job_id":"job-4","params":{}}
H→E  {"type":"audio_in","job_id":"job-4","rate":16000,"channels":1,"format":"f32le"}   [payload: 1600 samples f32]
E→H  {"type":"audio_out","job_id":"job-4","rate":16000,"channels":1,"format":"f32le"}   [payload: 1600 samples f32]
H→E  {"type":"end","job_id":"job-4"}
E→H  {"type":"progress","job_id":"job-4","fraction":1.0}
E→H  {"type":"result","job_id":"job-4","chunk":0,"final":true}   [payload: {"meta":{"sample_rate":16000}}]
E→H  {"type":"done","job_id":"job-4"}
```

## ۱۳. مثال لغو (cancel) حین streaming

```
H→E  {"type":"start","job_id":"job-5","params":{}}
H→E  {"type":"audio_in","job_id":"job-5","rate":16000,"channels":1,"format":"f32le"}   [payload]
E→H  {"type":"partial","job_id":"job-5"}   [payload: {"committed":"","provisional":"سلام"}]
H→E  {"type":"cancel","job_id":"job-5"}
E→H  {"type":"cancelled","job_id":"job-5"}
# هیچ پیام دیگری برای job-5 نمی‌آید؛ هسته در حالت Loaded منتظر job بعدی است
```

### ۱۳.۱ مثال race: job پیش از رسیدن `cancel` تمام می‌شود

```
H→E  {"type":"start","job_id":"job-6","params":{}}
H→E  {"type":"audio_in","job_id":"job-6","rate":16000,"channels":1,"format":"f32le"}   [payload]
H→E  {"type":"end","job_id":"job-6"}
E→H  {"type":"result","job_id":"job-6","chunk":0,"final":true}   [payload]
E→H  {"type":"done","job_id":"job-6"}
H→E  {"type":"cancel","job_id":"job-6"}
# هسته cancel را بی‌صدا نادیده می‌گیرد؛ فقط stderr، مثلاً:
#   cancel ignored: job-6 unknown or already finished
# هیچ پیامی روی stdout نمی‌آید؛ host job-6 را با وضعیت done نگه می‌دارد
H→E  {"type":"cancel","job_id":"job-does-not-exist"}
# باز هم هیچ پیامی روی stdout نمی‌آید؛ هسته در حالت Loaded منتظر job بعدی است
```

## ۱۴. تست‌های conformance اجباری (برای `tools/engine-conformance`)

هر هسته باید این موارد را پاس کند:
1. **load**: `hello` با `protocol=1`, `id`, `version` درست و سپس پاسخ `ready` به `load`.
2. **job**: `start` → ورودی → `end` → پیام‌های نتیجه → دقیقاً یک پایانی `done`؛ payload نتیجه ساختار معتبر دارد.
3. **cancel**: `start` → چند ورودی → `cancel` → دقیقاً یک `cancelled` در کمتر از ۵ ثانیه، بدون هیچ پیام دیگر برای همان `job_id`؛ job بعدی درست کار می‌کند. اگر در race پیام پایانی‌ای که قبل از `cancel` تعیین شده (`done` یا `error`) برسد، همان یک پایانی پذیرفته است و پیام دیگری نباید بیاید.
4. **cancel برای job تمام‌شده یا ناشناخته**: پس از پایان یک job (`done`/`cancelled`/`error`)، `cancel` با همان `job_id` و سپس `cancel` با یک `job_id` ناموجود فرستاده می‌شود → هسته هیچ پیام پروتکلی برنمی‌گرداند (نه `cancelled`، نه `error`)، پروسه کرش نمی‌کند، و job بعدی درست کار می‌کند. (لاگ روی stderr آزاد است.)
5. **ورودی خراب**: frame با JSON نامعتبر، type ناشناخته، یا payload بیش از سقف → `error` با کد مناسب؛ پروسه کرش نمی‌کند.
6. **shutdown**: `shutdown` → خروج با کد ۰ در کمتر از ۳ ثانیه.
7. **نتیجه بزرگ‌تر از 64KB** (مرز سقف هدر): خروجی‌ای که JSON نتیجه آن بیش از 65,536 بایت است (مثلاً OCR با خطوط زیاد یا متن بلند) باید کامل در `payload` برسد، header کوچک بماند، و host متن/lines را بیت‌به‌بیت بازسازی کند.
8. **نتیجه بزرگ‌تر از 8MB**: هسته نتیجه را به چند `result` با `chunk` پیوسته از 0 و `final: true` فقط در آخرین قطعه تقسیم کند؛ host متن و آرایه‌ها را به ترتیب کامل بازسازی کند؛ هر payload ≤ 8,388,608 بایت باشد.
9. **cancel حین streaming**: در میانه ارسال پیوسته `audio_in` و دریافت `partial`/`audio_out`، `cancel` فرستاده می‌شود؛ هسته در ۵ ثانیه `cancelled` می‌دهد، هیچ پیام دیگری پس از آن نمی‌آید، و job بعدی بدون restart درست کار می‌کند.
10. **ارسال و دریافت هم‌زمان حجم زیاد**: host پیوسته `audio_in` می‌فرستد (مثلاً چند برابر حجم ورودی) در حالی که هسته `audio_out`/`partial`/`progress` تولید می‌کند؛ هیچ deadlock، از دست رفتن frame، یا نقض سقف رخ ندهد و total bytes دریافتی و ارسالی مطابق باشد.

`engines/echo` باید همهٔ این تست‌ها را پاس کند و به‌عنوان مثال مرجع استفاده شود.
