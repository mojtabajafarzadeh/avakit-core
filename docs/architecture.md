# معماری avakit

سند مرجع معماری وب‌اپ محلی آفلاین `avakit` روی Linux/WSL (Ubuntu 24.04، x86_64) با UI در مرورگر.

## ۱. نمای کلی (Context)

`avakit` یک وب‌اپ محلی آفلاین است (سرور روی لینوکس/WSL اجرا می‌شود و UI در مرورگر باز می‌شود) که شش بخش پردازش محلی دارد:
- **STT** (تبدیل گفتار به متن + زمان‌بندی)
- **TTS** (تبدیل متن به گفتار)
- **Denoise** (حذف نویز از صوت)
- **OCR** (خواندن متن از تصویر/PDF)
- **Summarize** (خلاصه‌سازی متن با API سازگار با OpenAI یا llama.cpp داخلی)
- **Translate** (ترجمهٔ محلی متن با TinyTranslate و بسته‌های زبانی)

هر بخش یک **هسته (engine)** است که به صورت **پروسه جدا (sidecar)** اجرا می‌شود. Host (Python + FastAPI + WebSocket + SQLite) هیچ کتابخانه inference را link یا import نمی‌کند. UI (React در مرورگر) هیچ منطق مخصوص هسته‌ای ندارد و فقط از manifest هر هسته برای ساخت فرم‌ها استفاده می‌کند.

```
┌────────────────────────────────────────────────────────────────────┐
│  React UI (avakit app: apps/web/src) ── HTTP REST + WebSocket ──┐│
│  /stt /denoise /tts /ocr /summarize /translate /pipelines /library /models /settings /notices ││
└──────────────────────────────┬─────────────────────────────────────┘│
                               │
┌──────────────────────────────▼─────────────────────────────────────┐
│  Python Host (python/avakit)  FastAPI + WebSocket + SQLite  │
│  presentation ─▶ application (ports) ─▶ domain                   │
│                    ▲                                               │
│                    └── infrastructure (پیاده‌ساز portها)            │
│  EngineRegistry · Supervisor · JobQueue · Router · AudioIO ·     │
│  ArtifactStore · ModelManager · PipelineRunner · Settings        │
└──────────────────────────────┬─────────────────────────────────────┘
                               │ Engine Protocol v1 (stdin/stdout framed)
   ┌───────────────────────────┼───────────────────────────┬────────┐
   ▼                           ▼                           ▼        ▼
engine-tinyasr  (stt)   engine-pokka (tts)   engine-dpdfnet (denoise)  engine-bina (ocr)
engine-llm-api / engine-llama (summarize)   engine-tinytranslate (translate)
   (process per engine, manifest engine.json, models on disk)
```

## ۲. قواعد معماری ثابت (از AGENTS.md)

1. هر هسته یک پروسه جدا (sidecar) است. host هیچ کتابخانه inference را link نمی‌کند.
2. ارتباط host و هسته فقط با Engine Protocol v1 روی stdin/stdout. لاگ فقط روی stderr.
3. افزودن هسته جدید نباید نیاز به تغییر کد host یا UI داشته باشد (فقط پوشه + `engine.json`).
4. بخش‌ها همدیگر را import نمی‌کنند؛ تبادل فقط با Artifact است.
5. بعد از نصب مدل‌ها برنامه بدون اینترنت کار می‌کند. تنها ترافیک مجاز: دانلود مدل با کلیک کاربر و درخواست هسته `llm-api` به سرور OpenAI-compatible تنظیم‌شدهٔ کاربر (فقط هنگام اجرای job؛ هسته `llama` کاملاً محلی است).
6. هیچ مدلی داخل git نمی‌رود.

## ۳. لایه‌ها در host (`python/avakit`)

| لایه | مسئولیت | قواعد وابستگی |
|---|---|---|
| **presentation** (FastAPI routers + WebSocket handlers) | تبدیل route/request به فراخوانی application، DTOهای JSON (Pydantic) برای UI | فقط به application وابسته؛ هیچ منطق هسته‌ای ندارد |
| **application** | use caseها: `RunJob`, `CancelJob`, `SendArtifactTo`, `RunPipeline`, `InstallEngine`, `InstallModel`, `ImportAudio`؛ **تعریف portها** (Python `typing.Protocol`/ABC) در `application/ports.py` | فقط به domain و portهای خودش وابسته؛ هیچ API مخصوص tinyasr/pokka/... ندارد |
| **domain** | `Artifact`, `ArtifactKind`, `EngineDescriptor`, `EngineManifest`, `Job`, `JobStatus`, `PipelineGraph` (`domain/pipeline.py`: اعتبارسنجی ساختاری، تشخیص چرخه و ترتیب توپولوژیک خالص)، typeهای پروتکل، خطاهای دامنه | خالص، بدون IO، بدون FastAPI، بدون SQLite/HTTP |
| **infrastructure** | `ProcessSupervisor` (spawn/kill/restart با `asyncio`/`subprocess` و process group)، `ProtocolClient` (framing روی stdio)، `EngineRegistry` (scan/parse manifest)، `ArtifactStore` (SQLite + فایل)، `ModelManager` (دانلود/import/hash)، `AudioIO` (ffmpeg decode/resample + pypdfium2)، `JobQueue`، `Router`، `PipelineRunner`، `PipelineStore`، `SettingsStore`، `ProductStore` | **پیاده‌سازی portهایی است که در application (و برای typeهای خالص در domain) تعریف شده‌اند**؛ به application و domain وابسته است، نه برعکس |

قواعد لایه‌بندی:
- **portها (Protocolها/ABCها) در `application/ports.py` تعریف می‌شوند** (و برای typeهای کاملاً خالص در `domain`): `EngineRegistryPort`, `SupervisorPort`, `ArtifactStorePort`, `ModelManagerPort`, `AudioIoPort`, `PipelineStorePort`, `SettingsStorePort`, `ClockPort`. لایه `infrastructure` این portها را پیاده می‌کند و به application/domain وابسته است؛ application به هیچ ماژول مشخصی از infrastructure وابسته نیست و فقط portها را می‌شناسد. این وابستگی معکوس (Dependency Inversion) به تست application با fakeها و جلوگیری از قفل‌شدن application به frameworkها کمک می‌کند.
- `presentation` فقط به application وابسته است و نمی‌تواند مستقیم به `infrastructure` دسترسی داشته باشد.
- `domain` به هیچ کتابخانه خارجی (به‌جز stdlib و Pydantic در صورت نیاز) وابسته نیست.
- هیچ فایلی در host نام هسته‌های مشخص (`tinyasr`, `pokka`, `dpdfnet`, `bina`) را hardcode نمی‌کند. نام‌ها فقط در manifest و داده کاربر هستند.

### روش تست هر لایه
| لایه | روش تست |
|---|---|
| domain | unit test خالص با `pytest`؛ تست‌های property برای Artifact/Manifest/Protocol schema |
| application | unit test با fake/mock portهای infrastructure (بدون process واقعی) |
| infrastructure | integration test با `engines/echo` واقعی روی stdio؛ تست SQLite با دیتابیس در حافظه/فایل موقت؛ تست ModelManager با HTTP server محلی/فایل موقت؛ تست AudioIO با فایل‌های نمونه WAV/MP3/OGG/FLAC/M4A و PDF نمونه |
| presentation | تست endpointهای FastAPI با `httpx`/`TestClient` و WebSocket با `TestClient.websocket_connect`؛ UI با `npm run lint && npm run build`؛ E2E دستی در مرورگر روی `localhost` |
| sidecar (engine) | `tools/engine-conformance` برای هر هسته (از جمله echo) |
| UI | build با `npm run lint && npm run build`؛ تست کامپوننت (مثلاً Vitest + Testing Library) در کارت ۳ تصمیم‌گیری می‌شود؛ E2E دستی در مرورگر |

## ۴. اجزای اصلی Host

| جزء | مسئولیت |
|---|---|
| `EngineRegistry` | اسکن `~/.local/share/avakit/engines/<id>/engine.json` (یا `$XDG_DATA_HOME/avakit/...`)؛ parse/validate manifest؛ فهرست `EngineDescriptor`ها |
| `Supervisor` | چرخه عمر هر پروسه هسته: spawn با `start_new_session=True`، stdin/stdout pipes، timeout، restart خودکار یکبار پس از crash، سپس خطای UI؛ kill با `os.killpg` در shutdown برای جلوگیری از پروسه یتیم |
| `ProtocolClient` | framing Engine Protocol v1 (خواندن/نوشتن frame)، مهلت‌ها، اعتبارسنجی اندازه، نگاشت خطاهای پروتکل |
| `JobQueue` | صف کارها، bounded channel، لغو کار، ردیابی وضعیت و progress |
| `ArtifactStore` | ایجاد/خواندن/حذف Artifact در SQLite + فایل؛ زنجیره `parent_id`؛ تولید file پایدار زیر `~/.local/share/avakit/artifacts` |
| `Router` | ساخت فهرست مقصد «ارسال به…» از `accepts` هسته‌های نصب‌شده؛ آماده‌سازی ورودی بر اساس `accepts` (decode/resample صوت با ffmpeg، رندر PDF با pypdfium2)؛ ساخت Artifact مشتق با `parent_id` |
| `AudioIO` | decode و تبدیل sample rate فایل‌های صوتی (WAV/MP3/OGG/FLAC/M4A) با `ffmpeg` به PCM f32 mono؛ رندر PDF به تصویر ۲۰۰ DPI با `pypdfium2`؛ پخش صدا در مرورگر (HTMLAudioElement) |
| `ModelManager` | دانلود مدل با resume و بررسی SHA256، import از فایل محلی، پشتیبانی فایل‌های `.gz`، مدیریت لایسنس و هشدارها، محل ذخیره مدل‌ها |
| `PipelineRunner` | اجرای گراف پایپ‌لاین به ترتیب توپولوژیک: پورت‌های هر نود از manifest (`accepts`/`produces`)، سازگاری نوع و تبدیل PDF→تصویر، fan-out خروجی به چند مصرف‌کننده، ورودی اجرای هدف‌دار (`node_id`/`port`) برای پورت‌های اجباری بدون سیم، حفظ Artifactهای مراحل قبل در خطا و علامت‌زدن نودهای بعدی به‌صورت `skipped`/`cancelled` |
| `SettingsStore` | تنظیمات برنامه (میکروفون مرورگر، مسیرها، threads، لاگ) |

## ۵. جهت وابستگی‌ها

```
presentation ──▶ application ──▶ domain
                       │
                       ▼
               infrastructure ──▶ domain
```
- هیچ وابستگی برگشتی وجود ندارد.
- `engine-protocol` crate مشترک host و هسته‌ها است و فقط type/framing دارد.
- `engine-sdk` به `engine-protocol` وابسته است و در هر sidecar استفاده می‌شود.
- `fa-text` فقط در هسته TTS و در تست‌ها استفاده می‌شود.
- هسته‌ها (Rust) از host پایتون (`domain`/`application`) import نمی‌کنند (فقط `engine-protocol`/`engine-sdk`).
- crateهای Rust در `crates/` و `engines/` هستند؛ host پایتون هیچ crate Rust را کامپایل یا link نمی‌کند (قانون ۱).

## ۶. جریان داده (Data Flow)

### مسیر یک کار تک‌بخشی
```
UI: انتخاب هسته/مدل/ورودی → FastAPI endpoint (POST /api/jobs)
  → application::RunJob
    → EngineRegistry::get(engine_id) → manifest
    → Supervisor::ensure_running(engine_id) → spawn sidecar
      ← engine stdout: hello
      → Engine protocol: load(model_id, model_dir, params)
      ← engine stdout: ready
    → JobQueue::enqueue(Job)
      → AudioIO (در صورت نیاز تبدیل به rate مورد انتظار manifest/engine)
      → ProtocolClient: start(job_id, params)
      → audio_in chunks / text_in / file_in ...
      → end
      ← partial* (payload: committed/provisional)، progress*، audio_out*، result* (payload JSON؛ chunk تا final:true)
      ← done | cancelled | error (دقیقاً یکی)
    → ArtifactStore::create(Artifact{kind,path,text,meta,engine_id,parent_id})
  → UI event
```

### ارسال خروجی یک بخش به بخش دیگر («ارسال به…»)
1. خروجی هر job یک Artifact است (`kind` یکی از `audio`, `text`, `image`, `pdf`).
2. UI فهرست مقصدها را از `Router` («فهرست accepts هسته‌های نصب‌شده») می‌گیرد.
3. کاربر مقصد را انتخاب می‌کند؛ host برای هسته مقصد یک job جدید با ورودی Artifact قدیم می‌سازد. Artifact جدید `parent_id` را به منبع ارجاع می‌دهد.
4. هیچ بخشی مستقیماً از بخش دیگر import نمی‌کند؛ فقط Artifact در گردش است.

### ۶.۱ هم‌روندی host و engine
- host پایتون برای هر هسته: یک task/asyncio reader روی stdout، یک writer روی stdin، و یک reader لاگ stderr. جزئیات کامل مدل هم‌روندی و کانال‌های bounded در `docs/protocol.md` §۵.
- `cancel` از کانال کنترلی جدا (اولویت‌دار) ارسال می‌شود و هسته آن را با پرچم اتمیک حین پردازش می‌خواند.
- هر job دقیقاً یک پیام پایانی دارد: `done` | `cancelled` | `error`. پس از ارسال `cancel`، host با race مواجه می‌شود: اگر job پیش از رسیدن `cancel` تمام شده باشد `done`/`error` می‌رسد و host همان را وضعیت نهایی می‌گیرد؛ `cancel` برای job تمام‌شده یا ناشناخته بی‌صدا نادیده گرفته می‌شود (فقط log روی stderr). جزئیات در `docs/protocol.md` بخش ۴.

### ۶.۲ ورودی‌ها و تبدیل‌ها
- `file_in`: فقط برای فایل‌هایی که host از قبل روی دیسک آماده کرده (مثلاً رندر PDF یا فایل Artifact).
- `text_in`: payload JSON UTF-8 `{"text": ...}`؛ `partial`: payload `{"committed","provisional"}`؛ `result`: payload JSON `{"text","segments","lines","meta"}` با chunk اگر > 8MB.

### ۶.۳ آماده‌سازی ورودی و رندر PDF (قاعده عمومی)
1. **آماده‌سازی بر اساس manifest:** `Router` نوع Artifact منبع را با `accepts` هسته مقصد مقایسه می‌کند:
   - `audio` → هسته `audio` می‌پذیرد: host فایل را با `AudioIO` (ffmpeg) decode می‌کند و اگر نرخ موردنیاز متفاوت باشد با ffmpeg به نرخ مورد انتظار هسته تبدیل می‌کند (`accepts[].rate` یا `ready.output_rate`). خروجی TTS (۲۴۰۰۰ Hz) برای STT (۱۶۰۰۰ Hz) هم با همین مسیر ffmpeg تبدیل می‌شود؛ هیچ هسته‌ای به resampler دستی وابسته نیست.
   - `text` → هسته `text` می‌پذیرد: متن مستقیم در `text_in`.
   - `image` → هسته `image` می‌پذیرد: فایل تصویر در `file_in`.
   - `pdf` → اگر هسته `pdf` را در `accepts` دارد: فایل در `file_in`. اگر هسته فقط `image` دارد (مثل هسته OCR): host PDF را با `pypdfium2` (PDFium) صفحه‌به‌صفحه در **۲۰۰ DPI** (`scale = 200/72`) رندر می‌کند و نام هر صفحه را با الگوی `<artifact-id>-p001.png`، `<artifact-id>-p002.png`، … (سه رقم با صفر ابتدایی، شروع از ۱) در پوشه موقت job ذخیره می‌کند.
2. **اجرای چند صفحه‌ای:** هر صفحه یک job جدا با همان `params` و `job_id` مستقل است که به ترتیب شماره صفحه اجرا می‌شوند. اگر یک صفحه خطا بدهد، صفحات قبلی حفظ می‌شوند (خروجی Artifactهای جداگانه در Library با `parent_id` به PDF اصلی) و خطا برای همان صفحه گزارش می‌شود.
3. **تجمیع نتیجه:**
   - خروجی خام هر صفحه یک Artifact از نوع `text` است با `text` صفحه و `meta_json` شامل `{"page": n, "page_count": N, "source_artifact_id": "<id pdf>", "lines": [...], "detector": "..."}`.
   - پس از پایان همه صفحات، host یک Artifact تجمیعی هم می‌سازد (اگر بیش از یک صفحه باشد): `kind: "text"`، `text` = متن صفحات که با یک خط خالی (دو newline) از هم جدا شده‌اند، `meta_json` شامل `{"page_count": N, "pages": [{"page": 1, "artifact_id": "..."}, ...]}`، و `parent_id` = id Artifact PDF اصلی. اگر فقط یک صفحه باشد همان Artifact صفحه به عنوان خروجی اصلی نمایش داده می‌شود.
   - نام صفحه در `result.text` هیچ عنوان خودکار اضافه نمی‌کند؛ UI شماره صفحه را از `meta.page` نشان می‌دهد.
- برای هسته‌های دیگر، همین قاعده عمومی است: هر تبدیل نوع (مثل PDF→image) بر اساس `accepts` تصمیم‌گیری می‌شود و نام هیچ هسته‌ای در کد host نیست.

### Pipeline
ورک‌فلوی گرافی ذخیره‌شدنی (DAG) با مدل دادهٔ `nodes` و `edges` در `domain/pipeline.py`:
- هر نود `id`, `kind`, `engine_id` (یا خودکار), `model_id`, `params` و `position` دارد؛ هر یال `source`, `target`, `source_port`, `target_port` دارد. گراف باید بی‌چرخه باشد و هر پورت ورودی فقط یک سیم بپذیرد؛ خروجی می‌تواند به چند نود وصل شود (fan-out).
- نودهای `kind: "input"` و `kind: "output"` به گراف اضافه شدند: نود ورودی فقط سوکت ارسال و پورت‌های `{id, label, type}` دارد و نود خروجی برای هر پورت یک سوکت دریافت و یک سوکت ارسال متناظر (نمایش و عبور بدون تغییر در صورت اتصال ادامه) دارد. سقف ۱۰ نود در مجموع حفظ می‌شود و نمای قدیمی `steps` فقط نودهای هسته را شامل می‌شود.
- `graph_json` در migration 8 به جدول `pipelines` اضافه شد؛ ردیف‌های قدیمی `steps_json` هنگام راه‌اندازی به گراف خطی تبدیل می‌شوند و `steps` فقط به‌عنوان نمای توپولوژیک/سازگار برگردانده می‌شود. ورودی قدیمی `steps` در API هم پذیرفته و به گراف تبدیل می‌شود. سه preset در PLAN هنگام seed به گراف تبدیل می‌شوند:
  - `mic → denoise → stt`
  - `ocr → tts`
  - `stt → tts`
- پورت‌های ورودی نودِ دارای هستهٔ مشخص از `accepts` manifest می‌آیند (پورت‌های `optional` اختیاری‌اند) و خروجی از `produces`؛ نود خودکار یک پورت عمومی `in`/`out` دارد و سازگاری نوع در زمان اجرا با manifest هستهٔ حل‌شده بررسی می‌شود. سازگاری `pdf → image` با تبدیل host مجاز است.
- هر نود یک بار به ترتیب توپولوژیک اجرا می‌شود و Artifact خروجی‌اش با `artifact_id` به همهٔ مصرف‌کننده‌ها می‌رسد. ورودی‌های اجرای کاربر می‌توانند با `node_id` و `port` به پورت مشخصی هدف‌گذاری شوند؛ ورودی بدون هدف برای سازگاری با درخواست‌های خطی قبلی به ریشهٔ سازگار می‌رسد. پورت‌های اجباری بدون سیم از ورودی اجرا پر می‌شوند و پورت اختیاری بدون سیم نادیده گرفته می‌شود.
- خطا در هر نود خروجی مراحل قبل را حفظ می‌کند و Artifactهای ساخته‌شده در Library می‌مانند؛ نود جاری `error`، نودهای بعدی `skipped` و در لغو نودهای باقی‌مانده `cancelled` می‌شوند. رکورد اجرا `node_id` و وضعیت همهٔ نودها، `error_node_id` و رویدادهای `pipeline://step`/`pipeline://terminal` را برمی‌گرداند. داده بین نودها با کلید `(node_id, port_id)` مسیریابی می‌شود؛ نودهای ورودی/خروجی بدون موتور و Job وضعیت و رویداد مرحله دارند، خروجی‌های هر پورت نود خروجی در `run.outputs` (`node_id`, `port`, `type`, `artifact_id`) ثبت می‌شوند و ورودی مستقیم به خروجی فقط یک بار (در صورت نبود Artifact) در کتابخانه ساخته و در انشعاب‌ها/عبورها بازاستفاده می‌شود. نود ورودی/خروجی بدون اتصال و پورت عبوری بدون منبع پیش از ایجاد اجرا با نام نود و پورت خطا می‌دهند و `pdf → image` فقط برای هستهٔ سازگار مجاز است.

### میکروفون در مرورگر (در نسخه ۱)
ضبط میکروفون فقط در مرورگر با `navigator.mediaDevices.getUserMedia` روی `localhost` (Secure Context) انجام می‌شود و PCM خام f32 با WebSocket به host ارسال می‌شود. هیچ ضبط صدای native (cpal/sounddevice/libasound2-dev) در host نیست. dictation سراسری، hotkey و پنجره شناور از نسخه ۱ حذف شده‌اند.

## ۷. مدیریت پروسه و خطا

| وضعیت | رفتار |
|---|---|
| spawn اولین بار | Supervisor پروسه را با `stdin/stdout` pipe و `stderr` به لاگ اجرا می‌کند؛ منتظر `hello` می‌ماند (timeout قابل تنظیم، پیش‌فرض 10 ثانیه) |
| عدم تطابق `protocol` در `hello` | خطای `protocol_mismatch` به UI، پروسه terminate می‌شود |
| `load` | timeout 60 ثانیه؛ خطای `load_failed` یا `model_not_found` به UI |
| crash (exit غیرعادی) در حین job | Supervisor یک بار restart خودکار می‌کند؛ اگر دوباره شکست خورد یا job در حال اجرا بود: `engine_crashed` به UI، job با وضعیت `failed` نگه داشته می‌شود و خروجی‌های partial قبلی حفظ می‌شوند |
| crash در حالت idle | یک restart خودکار؛ در صورت شکست، هسته در وضعیت `unavailable` |
| cancel | host `cancel(job_id)` می‌فرستد؛ پایانی مورد انتظار `cancelled` است، ولی در race `done` یا `error` هم پذیرفته می‌شود؛ `cancel` برای job پایانی‌شده/ناشناخته بی‌صدا نادیده گرفته می‌شود؛ اگر هسته در مهلت مشخص (پیش‌فرض 5 ثانیه) هیچ پایانی نداد پروسه kill و restart می‌شود |
| بستن برنامه | supervisor `shutdown` می‌فرستد، 3 ثانیه صبر، سپس kill؛ در POSIX kill روی process group (`os.killpg`) همه فرزندان را می‌بندد و در ویندوز پروسهٔ موتور با `proc.kill()` بسته می‌شود تا پروسه یتیم نماند |
| ویندوز | `engine-<id>.exe` به‌جای نام بدون پسوند resolve می‌شود؛ `start_new_session` و `os.killpg` فقط در POSIX استفاده می‌شوند؛ متغیرهای محیطی لازم ویندوز (`SYSTEMROOT`، `TEMP`، `TMP`، `USERPROFILE`، `LOCALAPPDATA`، `APPDATA`، `COMSPEC`، `PATHEXT`، ...) به موتورها پاس داده می‌شوند و موتور/ffmpeg بدون پنجرهٔ کنسول اجرا می‌شوند |
| خروجی بیش از سقف | frame با `header_len > 64KB` یا `payload_len > 8MB` → `protocol_error` و بستن اتصال |
| stderr | فقط برای لاگ، در فایل لاگ برنامه ذخیره می‌شود؛ هرگز به عنوان پیام پروتکل خوانده نمی‌شود |
| CPU بدون AVX2 | در `crates/engine-sdk/src/cpu.rs` پیش از شروع حلقه پروتکل: روی x86_64 بدون AVX2 پیام خوانا روی stderr (`CPU does not support AVX2...`) و خروج با کد 78 (بدون crash داخل کتابخانه native). Supervisor کد خروج و آخرین خط لاگ stderr هسته را در پیام `engine_start_failed` به UI می‌دهد. با `AVAKIT_ALLOW_NO_AVX2=1` عبور ممکن است. |
| بیکاری | پس از 5 دقیقه بیکاری هسته unload و پروسه متوقف می‌شود (کارت ۱۸) |

## ۸. Artifact (مدل داده)

جدول SQLite (طبق PLAN، در `ArtifactStore`):
```sql
CREATE TABLE artifacts(
  id TEXT PRIMARY KEY, kind TEXT CHECK(kind IN('audio','text','image','pdf')),
  path TEXT, text TEXT, meta_json TEXT NOT NULL,
  parent_id TEXT REFERENCES artifacts(id), engine_id TEXT, created_at INTEGER NOT NULL);
```
- `kind` دقیقاً چهار مقدار دارد؛ نوع جدید لازم نیست.
- `meta_json` برای هر نوع حداقل شامل: `mime`, `duration_ms`, `sample_rate`, `channels`, `language`, `segments`/`lines`، `engine_id`, `model_id`, `params`.
- فایل‌های حجیم (audio/image/pdf) روی دیسک در `~/.local/share/avakit/artifacts/<artifact-id>.<ext>` نگه داشته می‌شوند و `path` نسبی/مطلق آن است.
- `accepts` هسته OCR فقط `[{"type":"image"}]` است. تبدیل `pdf` به تصویر قاعده **عمومی host** است، نه مخصوص باینا: اگر Artifact از نوع `pdf` به هسته‌ای فرستاده شود که `image` را در `accepts` دارد ولی `pdf` را ندارد، host ابتدا PDF را با `pypdfium2` به صفحات تصویری ۲۰۰ DPI تبدیل می‌کند و برای هر صفحه یک job با همان `params` اجرا می‌کند. جزئیات شماره‌گذاری و تجمیع در §۶.۳.

### امکان‌سازی (کارت ۷، پیاده‌سازی‌شده)

- پیاده‌سازی: `python/avakit/infrastructure/db.py` (sqlite3، migration با `PRAGMA user_version=1`) و `python/avakit/infrastructure/artifact_store.py`.
- جدول `artifacts` علاوه بر ستون‌های PLAN، ستون‌های افزودنی `job_id TEXT`، `size_bytes INTEGER`، `mime TEXT`، `valid INTEGER NOT NULL DEFAULT 1` دارد (همان معنای PLAN حفظ شده).
- `id` با `uuid4().hex` ساخته می‌شود و هر id ورودی با `^[a-f0-9]{32}$` اعتبارسنجی می‌شود؛ `path`のみ با ترکیب `artifacts_dir / f"{id}.{ext}"` ساخته می‌شود (هیچ‌گاه از رشته کنترل‌نشده).
- هر job موفق یک Artifact می‌سازد: `denoise`/`tts` → `audio` (WAV 16-bit PCM از `audio_out`، با `wave`)، `ocr`/`stt`/`summarize`/`translate` → `text`، و برای هر kind دیگرِ موتور با خروجی متنی → `text`. `meta_json` شامل `engine_id`، `engine_kind`، `model_id`، `params` (مقادیر `secret: true` ماسک‌شده با `***`)، `mime` و فیلدهای `meta` موتور (`sample_rate`، `samples`، `duration_ms`، `language`، `page_count`، `lines`، `segments`) است. `job.artifact_id` / `job.artifact_ids` در پاسخ job برمی‌گردد.
- ورودی job می‌تواند به جای فایل، `{"artifact_id": "<id>"}` باشد؛ در این صورت `parent_id` خروجی به همان Artifact وصل می‌شود.
- API کتابخانه:
  - `GET /api/artifacts?kind=&limit=&offset=` → `{artifacts: [...], total}` (بدون متن کامل؛ `text_preview` حداکثر ۲۰۰۰ کاراکتر)
  - `GET /api/artifacts/{id}` → جزئیات کامل + `children`
  - `GET /api/artifacts/{id}/chain` → `{chain: [root, ..., id]}`
  - `GET /api/artifacts/{id}/content` → متن خام یا فایل (پشتیبانی `Range`/206 برای `<audio>`؛ `?download=true` با `Content-Disposition: attachment`؛ `?max_chars=N` برای متن)
  - `DELETE /api/artifacts/{id}` → حذف ردیف + فایل؛ فرزندان حفظ و `parent_id` آن‌ها `NULL` می‌شود
  - `GET /api/artifact-targets/{id}` → فهرست هسته‌های سازگار بر اساس `accepts`
  - `POST /api/artifacts/{id}/send` با `{engine_id, model_id?, model_dir?, params?}` → ایجاد job جدید با `parent_id = id`
- صفحه `/library` (`apps/web/src/pages/LibraryPage.tsx`): فهرست/فیلتر/صفحه‌بندی، جزئیات، پخش صدا، نمایش تصویر/متن، لینک PDF، دریافت فایل، حذف، زنجیره parent و فرزندان، و «ارسال به…».
- خطاها: `artifact_not_found` (404)، `artifact_write_failed` (500)، `invalid_input` برای kind ناسازگار (400).

## ۹. قرارداد manifest (`engine.json`)

مسیر: `~/.local/share/avakit/engines/<id>/engine.json` (یا `$XDG_DATA_HOME/avakit/engines/<id>/engine.json`). نمونه از PLAN (`PLAN.md` §3.1):
```json
{
  "protocol": 1,
  "id": "tinyasr",
  "version": "0.1.0",
  "kind": "stt",
  "exec": "engine-tinyasr",
  "accepts": [{"type": "audio", "rate": 16000, "channels": 1}],
  "produces": ["text"],
  "streaming": true,
  "languages": ["fa", "en"],
  "models": [{
    "id": "en-fa", "default": true,
    "files": [{"name": "en-fa.tzf", "url": "...", "sha256": "...", "size": 34619127}],
    "license": "GPL-3.0-or-later", "commercial_use": true
  }],
  "params": {"threads": {"type": "integer", "default": 4, "min": 1, "max": 16}}
}
```
- `protocol` باید `1` باشد.
- `id` یکتا و فقط `[a-z0-9-]`.
- `kind` یکی از `stt`, `tts`, `denoise`, `ocr`, `summarize`, `translate` (شرح داده‌ای؛ UI بر اساس آن صفحه را می‌سازد).
- `exec` نام فایل اجرایی داخل همان پوشه هسته است (مسیر نسبی به پوشه هسته؛ در لینوکس binary یا اسکریپت با اجازه اجرا).
- `accepts`: فهرست نوع ورودی قابل قبول؛ `type` یکی از `audio`, `text`, `image`, `pdf` (همان `kind`های Artifact). `rate`/`channels` اختیاری برای `audio`. ورودی با `"optional": true` (مثل `{"type":"audio","rate":24000,"channels":1,"optional":true}` برای voice cloning در pokka) هسته را به مقصد «ارسال به…» تبدیل نمی‌کند، اما job می‌تواند یک فایل صوتی مرجع همراه ورودی اصلی بفرستد (با نرخ اعلام‌شده decode و به ۵ ثانیه محدود می‌شود؛ برای میکروفون زنده قابل استفاده نیست).
- `produces`: فهرست نوع خروجی (`text`, `audio`, `text+boxes`, ...) — برای UI و Router.
- `models`: هر مدل با `id`، `default`، `files` (هر فایل `name`, `url`, `sha256`, `size`؛ یا `git_sha1`/`uncompressed_size` برای فایل‌های gzip با تأیید git blob و حجم بازشده)، `license`, `commercial_use`. فایل‌ها می‌توانند `.gz` باشند که ModelManager باز می‌کند. هر مدل می‌تواند `addons` هم داشته باشد: گروه‌های دانلود اختیاری با `id` یکتا، `name` و `files` که فایل‌هایشان در همان پوشهٔ مدل پایه ذخیره می‌شود (مثل بسته‌های زبان TinyTranslate) و نباید با فایل‌های مدل پایه یا سایر addonها تداخل داشته باشند.
- `api_model` (اختیاری): پشتیبانی از مدل‌های API بدون فایل؛ `params` نام پارامترهای manifest را که یک مدل API را می‌سازند فهرست می‌کند (مثل `base_url`/`model_name`/`api_key`)، `required` فیلدهای الزامی، `id_from` منبع پیشنهاد `model_id` و `url_param` آدرس منبع است. UI فرم افزودن مدل API را از همین پارامترها می‌سازد و host مقادیر ذخیره‌شده هر مدل را هنگام اجرای job در params اعمال می‌کند.
- `params`: schema تنظیمات که UI فرم آن را می‌سازد: `type`: `integer|number|string|boolean|enum`، `default`، `min`/`max` برای عددی، `options` برای enum؛ فیلدهای اختیاری `option_labels` (نگاشت مقدار گزینه به برچسب خوانا برای enum، مثل نام زبان‌ها)، `label`، `description`، `advanced: true` (نمایش در بخش بازشونده «تنظیمات بیشتر»)، `multiline: true` (textarea تمام‌عرض برای رشته)، `secret: true` (ورودی رمز عبور؛ ماسک `***` در پاسخ job/WebSocket و `meta.params`)، `load: true` (پارامتری که هسته در پیام `load` می‌خواند؛ host فقط همین پارامترها را در `load` می‌فرستد و در مقایسهٔ بارگذاری مجدد استفاده می‌کند تا تغییر پارامترهای زمان اجرا مثل `language` یا پرامپت مدل را دوباره load نکند) و `choices_from` (پیشنهاد مقدار از نام فایل‌های مدل انتخاب‌شده؛ مثلاً فهرست صداهای `voices/presets/*.safetensors`).
- UI هیچ فرضی دربارهٔ نام فیلدهای `params` ندارد؛ فقط schema را رندر می‌کند.

## ۱۰. هسته‌های اولیه و وضعیت بررسی سورس

| هسته | بخش | نحوه اتصال | وضعیت سورس |
|---|---|---|---|
| `tinyasr` | STT | `tinyasr` crate vendored از VoxaLocal (`vendor/tinyasr`، commit `8d642644`) | تأیید شده |
| `pokka` | TTS | path dependency به `bgub/pokka/rust/pokka-core` commit `13eb32da...` (`pokka-core` 1.0.5) | تأیید شده |
| `dpdfnet` | Denoise | `sherpa-onnx` crate 2.0.4 (`OfflineSpeechDenoiser`/`OnlineSpeechDenoiser` + DPDFNet config) | تأیید شده (تست واقعی در کارت ۲) |
| `bina` | OCR | ریپوی `Reza2kn/Bina-0.4-Microscopy-Rust` (sha `126d4cc09035b60b204cdb08fa1e68588fa36b8e`) روی `ort =2.0.0-rc.15` | تأیید شده |
| `llm-api` | Summarize | هر API سازگار با OpenAI (`POST {base_url}/chat/completions`) با `ureq` (rustls)؛ مدل‌های API از صفحه `/models` با `api_model` تعریف می‌شوند | پیاده‌سازی‌شده |
| `llama` | Summarize | llama.cpp داخلی با crate `llama-cpp-2 = 0.1.161` و مدل GGUF (Qwen2.5-1.5B-Instruct) | پیاده‌سازی‌شده |
| `tinytranslate` | Translate | crate `tinytranslate` (git commit `7a5531ca`) با مدل modular `.ttpack`: مدل پیش‌فرض `fa-de-en` و ۷۹ زبان به‌صورت addon | پیاده‌سازی‌شده |

### ۱۰.۱ STT: tinyasr (نسخه vendored)
- کد از VoxaLocal `vendor/tinyasr` (commit `8d642644def2aa88ed47908db3bb71163f25b207`) که بر پایه `dkaraush/tinyasr` commit `42d8e11e13653f73c99978521de1c5dd145d0332` است.
- پچ‌های محلی نسبت به `42d8e11` (فقط در سه فایل):
  - `src/lib.rs`: افزودن `pub use model::{inspect_tzf_metadata, TzfMetadata};` و تغییر `version()` از `4` به `5` و توضیح TZF5.
  - `src/model.rs`: افزودن `pub struct TzfMetadata` و `pub fn inspect_tzf_metadata(&[u8]) -> Result<TzfMetadata, &'static str>`، پشتیبانی TZF5 و `first_block_all`/`first` در `file_langs`.
  - `src/compat.rs`: افزودن `roundf`/`Round` برای `no_std`.
  - سایر فایل‌ها (`fbank.rs`, `ffi.rs`, `file.rs`, `kernels.rs`, `no_std_runtime.rs`, `onnx.rs`, `par.rs`, `pool.rs`, `session.rs`, `text.rs`, `vad.rs`) بایت‌به‌بایت با `42d8e11` یکسان‌اند.
- API اصلی (vendor):
  - `tinyasr::Models::load(Files { asr: &[u8], vad: &[u8] }) -> Result<Models, &'static str>`
  - `Models::set_threads(&mut self, threads: usize)`
  - `Models::langs(&self) -> Vec<&str>`، `Models::chunk_ms(&self) -> u32`
  - `Session::new(&Models, langs: &[&str], Options { start_lang, clock, decode_rtf, beam }) -> Session`
  - `Session::push(&[f32]) -> Vec<Event>`، `Session::finish() -> Vec<Event>`
  - `Transcription::new(&Models, audio: &[f32], langs: &[&str], beam: usize) -> Transcription` (iterator)
  - `Event::{Commit(Vec<Word>), Partial { open: Vec<Word>, tail: Vec<Word> }, Language(String), Eou { at, p }}`
  - `SAMPLE_RATE = 16_000`، `DEFAULT_BEAM = 4`.
- نکته مهم: در HEAD فعلی upstream (`39021c53...`) امضاها به تک‌زبانه تغییر کرده‌اند؛ طبق تصمیم شما به آن ارتقا نمی‌دهیم.
- مدل‌ها: `en-fa.tzf` (۳۴٬۶۱۹٬۱۲۷ بایت، sha256 `35464d05...`) و `shenava-rizeh-v1.6.tzf` (۳۴٬۶۱۹٬۱۲۷ بایت، sha256 `df181fd7...`) و `silero_vad.onnx` مشترک (۲٬۳۲۷٬۵۲۴ بایت، sha256 `1a153a22...`؛ از `src-tauri/models/silero_vad.onnx.gz` با gz sha256 `cf8770c9...`؛ فایل `models/silero_vad.onnx.gz` و نسخه HF Shenava با sha256 `f6f4407b...` با tinyasr سازگار نیستند).

### ۱۰.۲ TTS: pokka
- `pokka-core` نسخه 1.0.5، Apache-2.0، از `https://github.com/bgub/pokka` commit `13eb32dabc2c258e466e2f7f9c36a4fe9d13f4f0` (در crates.io منتشر نشده).
- API اصلی: `PokkaModel::from_dir(dir, quantize_flow_to_q8) -> Result<Self, String>`، `PokkaModel::resolve_voice(&self, voice_or_lang, variety) -> Result<(usize, &[f32]), String>`، `PokkaModel::stream_tokens(&self, token_ids, voice_latents, voice_frames, params, noise_override, on_chunk: FnMut(&[f32])) -> GenStats`، `PokkaModel::stream_until(...)`، `PokkaModel::synthesize_tokens(...) -> (Vec<f32>, GenStats)`.
- `PokkaFrontend::from_bundle_dir(dir)` و `encode(language, text, variety) -> Vec<u32>` متن را به token id تبدیل می‌کند. `GenParams { temp, eos_threshold, steps_after_eos, min_steps_before_eos, max_steps, chunk_frames, seed }`. هسته `engines/pokka` این فیلدها را به‌همراه `language`، `voice`، `voice_variety` (به `resolve_voice` و `encode` داده می‌شود)، `normalize`، `voice_clone`/`voice_consent` و پارامترهای `load` شامل `threads` و `q8_flow` (`quantize_flow_to_q8` در `from_dir`) از manifest می‌پذیرد.
- نرخ خروجی: `config.json` هر دو bundle: `vocos.config.sample_rate = 24000`، `defaults.sample_rate = 24000`؛ کد `pokka-core/src/config.rs` مقدار پیش‌فرض ۲۴۰۰۰ دارد. خروجی PCM f32 mono 24kHz است.
- voice cloning: در `rust/pokka-cli/src/main.rs` ورودی WAV وجود ندارد و فقط با token id کار می‌کند (`pokka-cli <bundle_dir> <tokens_comma_sep> [--voice ...]`). مسیر واقعی clone در پایتون است: `pokka/cli.py:146-148` تشخیص می‌دهد `-v` مسیر فایل صوتی است و `tts.encode_voice(vpath, max_seconds=...)` را صدا می‌زند؛ `pokka/inference/tts.py:124-162` فایل را با `soundfile` می‌خواند، در صورت نیاز با `scipy.signal.resample_poly` به ۲۴۰۰۰ Hz می‌برد و به `self.model.encode_voice(wav, max_seconds)` می‌دهد؛ این متد Rust در `rust/pokka-py/src/lib.rs:79` است: `MimiEncoder::from_file(bundle/model.safetensors)` و `encoder.encode(&samples)` -> ماتریس `[frames, 32]` (هر frame = ۸۰ms، بردار ۳۲ بعدی). پس در Rust باید `pokka_core::mimi::MimiEncoder` را مستقیم فراخوانی کنیم (مونو ۲۴kHz، حداکثر ۵ ثانیه) تا `voice_latents`/`voice_frames` ساخته شود. خروجی `encode` بردار مسطح f32 است (طول = frames×32).
- مدل‌ها: `pokka-mini-q8` پیش‌فرض (`model.safetensors` ۱۵۱٬۴۸۰٬۴۸۴ بایت، sha256 `a3f068aa...`) و `pokka-q8` (۴۸۶٬۵۷۶٬۵۶۸ بایت، sha256 `ab8ede47...`)؛ هر دو ۳۰/۴۰ صدای built-in دارند، از جمله Persian `fa` (CC0-1.0، Mana-TTS).
- نرمال‌ساز داخلی pokka فقط برای زبان‌های غیرفارسی تابع اختصاصی دارد (`normalizer/mod.rs` برای `fa` فقط `keep_joiners` دارد)، پس `crates/fa-text` قبل از TTS لازم است.

### ۱۰.۳ Denoise: DPDFNet
- Crate `sherpa-onnx` نسخه 2.0.4 (Apache-2.0) از crates.io؛ `sherpa-onnx-sys` 2.0.4.
- API موجود در crate:
  - `OfflineSpeechDenoiserConfig { model: OfflineSpeechDenoiserModelConfig { dpdfnet: OfflineSpeechDenoiserDpdfNetModelConfig { model: Option<String>, attenuation_limit_db: f32 }, num_threads, debug, provider, .. } }`، `OfflineSpeechDenoiser::create(&config) -> Option<Self>`، `run(&self, samples: &[f32], sample_rate: i32) -> DenoisedAudio { samples: Vec<f32>, sample_rate: i32 }`، `sample_rate() -> i32`.
  - `OnlineSpeechDenoiserConfig { model: OfflineSpeechDenoiserModelConfig }`، `OnlineSpeechDenoiser::create(&config) -> Option<Self>`، `run(&self, samples: &[f32], sample_rate: i32) -> DenoisedAudio`، `flush(&self) -> DenoisedAudio`، `reset(&self)`، `sample_rate() -> i32`، `frame_shift_in_samples() -> i32`.
  - در upstream `online-speech-denoiser-impl.cc` هم GTCRN و هم **DPDFNet** پشتیبانی می‌شوند (`OnlineSpeechDenoiserDpdfNetImpl`). پروفایل‌های مجاز online: `dpdfnet_16khz`, `dpdfnet2_8khz`, `dpdfnet8_8khz`, `dpdfnet2_48khz_hr`, `dpdfnet8_48khz_hr`؛ امضای spec تک‌فریم `[1, 1, F, 2]`.
- مدل: `Ceva-IP/DPDFNet` HF `onnx/baseline.onnx` = ۸٬۷۲۲٬۷۰۷ بایت، sha256 `371d26182aff0e1e0d31354e24c81f79cd57458f5a7dd003fc10a7ebf64255e0`.
- sherpa-onnx release asset `speech-enhancement-models/dpdfnet_baseline.onnx` = ۸٬۷۹۱٬۰۳۵ بایت، sha256 `debaf0e8893479fca91b8b4c1eae8db195aa8980ccc9012f5809fde2b738151a` — با پروفایل `dpdfnet_16khz`، sample_rate 16000، n_fft 320، hop 160، window 320، window_type vorbis، pad_mode reflect، freq_bins 161، erb_bins 32، spec_bins 96، state_size 38256، و metadata کامل `model_type = dpdfnet`, `version = 1`، ورودی‌های `spec`, `state_in` و خروجی‌های `spec_e`, `state_out`. **این فایل metadata لازم برای sherpa-onnx را دارد و می‌تواند ورودی fast-dpdfnet باشد؛ تأیید نهایی با تست واقعی در کارت ۲.**
- fast-dpdfnet (فقط زمان build): `fast-dpdfnet optimize --mode t1 --model <path>/baseline.onnx --output-dir ./models`؛ خروجی `baseline_t1_fp32.onnx` و `baseline_t1_qint8.onnx` با metadata اصلی حفظ‌شده (`graph_opt.py:384-386,405-406`) و امضای tensor اصلی. نیازمند `onnx`، `torch`، `onnxruntime` (در `pyproject.toml` extras `convert`). نکته: `hub.py` در fast-dpdfnet نام `dpdfnet_baseline.onnx` را برای HF CEVA می‌سازد که ۴۰۴ است؛ مسیر فایل محلی را مستقیم بدهید.

### ۱۰.۴ OCR: Bina 0.4 Microscopy Rust
- ریپوی رسمی: `https://huggingface.co/Reza2kn/Bina-0.4-Microscopy-Rust` (Hugging Face، sha `126d4cc09035b60b204cdb08fa1e68588fa36b8e`، 2026-11-30). لایسنس `cc-by-nc-4.0`.
- `Cargo.toml`: نام `bina_microscopy` نسخه `0.2.0`، license `CC-BY-NC-4.0`، dependencies: `anyhow = "1"`, `image 0.25` (png/jpeg/webp/tiff)، `serde_json = "1"`، `ort = "=2.0.0-rc.15"` (با features `std`, `download-binaries`, `tls-rustls`, `copy-dylibs`, `api-23`)، optional: `tract-onnx = "0.23"`, `tract-linalg = "0.23"` (feature `tract`).
- `src/main.rs` (۳۰٬۸۲۴ بایت) کل pipeline را دارد:
  - `mod engine` با `DetNet::load/run` (ورودی `x`، خروجی `prob`)، `ReaderNet::load/run` (ورودی‌های `x` و `widths`، خروجی `logprobs`). در بک‌اند `ort` از `Session::builder(env).with_optimization_level(Level3).with_intra_threads(threads).commit_from_file(p)` استفاده می‌شود؛ ورودی‌ها با `ort::inputs![...]` و `ort::value::Tensor::from_array`.
  - `struct Microscopy { dets, alpha, bidi, parallel }`؛ `Microscopy::new(dir, single, reader_file, threads, parallel)`: خواندن `vocab.json` («chars»)، `vocab_bidi.json` (map کاراکتر → [کلاس, mark])، ساخت `det_main.onnx` (thr 0.3، hf 1.6) و `det_print.onnx` (thr 0.2، hf 1.9) مگر `single`، برای هر مسیر detector یک `ReaderNet` جدا. `parallel` از پارامتر manifest می‌آید و در نبودش `BINA_SEQUENTIAL` تعیین می‌کند.
  - `Microscopy::lines`: resize با Area/Linear به مضرب ۳۲ (حداکثر ضلع ۱۰۲۴)، ورودی `[1,3,h,w]` نرمال‌شده `/127.5 - 1`، آستانه (`thr`)، مؤلفه‌های ۸-همبند، `min_area_rect`، padding عرض `0.6*lh` و `lh = kh*hf`.
  - `crop_line64`: نقشه جوهر ۶۴px ارتفاع، نرمال‌سازی؛ `Microscopy::read`: دسته‌های ۳۲تایی، P مضرب ۸، CTC greedy روی `logprobs` (آلفا = `alpha[bi-1]`، `bi != 0`، حذف تکرار)، `bidi.flip`، conf = میانگین exp(logprob).
  - `clean`: حذف نویز، `partial_ratio` ≥ 80 و overlap > 0.5.
  - `run(path)`: `image::open(path)` → RGB → خاکستری `(p0*19595+p1*38470+p2*7471+0x8000)>>16`؛ دو شاخه detector روی threadهای جدا مگر `parallel=false` (که با `BINA_SEQUENTIAL=1` هم قابل خاموش‌کردن است)، امتیاز `sum(len(text)*conf)` برای `conf>=0.8`، خروجی JSON: `{ "text": lines.join("\n"), "lines": [{"box": [x0,y0,x1,y1], "text", "confidence"}], "detector": name }`.
  - CLI: `bina-microscopy [--models DIR] [--out DIR] [--single] [--reader FILE] IMAGE...`؛ `BINA_THREADS=n` (پیش‌فرض 4).
  - فقط تصاویر PNG/JPEG/WebP/TIFF؛ **PDF را رندر نمی‌کند** — در host پایتون رندر PDF با `pypdfium2` (نسخه 5.16.0، BSD-3-Clause/Apache-2.0؛ PDFium داخل wheel است) در ۲۰۰ DPI انجام می‌شود. `pypdfium2` در این محیط نصب نیست؛ نصب آن در کارت ۹ (`pip install pypdfium2`). نسخه PDFium داخل pypdfium2 عرضه می‌شود و باینری `pdfium-win-x64.tgz` از `bblanchon/pdfium-binaries` برای لینوکس استفاده نمی‌شود (لینکوس معادل: `pdfium-linux-x64.tgz` ۴٬۰۴۵٬۱۶۰ بایت، sha256 `c6574db9540041abed514ec5ab51a764a281b9c36bee764b81397ac39ead63a8`).
- فایل‌های مدل در همین ریپو با commit pin: `https://huggingface.co/Reza2kn/Bina-0.4-Microscopy-Rust/resolve/126d4cc09035b60b204cdb08fa1e68588fa36b8e/models/...`
  - `reader.onnx` ۳۲٬۵۹۱٬۴۶۳ بایت sha256 `59033bc388a3b02387dc23593b62bc8af0eef0e5076d309ae2ffb53381e3a512`
  - `reader.int8.onnx` ۸٬۹۱۲٬۷۳۲ بایت sha256 `6f63a4f371541961c46afe32a7887ff73d173458187eca2971bfd80a06c308e2`
  - `det_main.onnx` ۲٬۸۵۰٬۰۰۵ بایت sha256 `7e7c165543674861b21d38fe69705ad4ca651cdc068cf28ca1fbf8a93cade48b`
  - `det_print.onnx` ۲٬۸۴۹٬۹۸۵ بایت sha256 `1dc6aea3a33db941c0cb991d9820dc81cdbd3e8807aa9ef5a4b9b60d207bd8ff`
  - `vocab.json` ۲۰٬۰۰۷ بایت sha256 `d4330d46b65dca6f328fa6191bf02240c819ad83d9216bd9c78c13de895048dc`
  - `vocab_bidi.json` ۳۲٬۸۶۱ بایت sha256 `a19b9213e7f2831a865182b6c18c9b44522882dc5ad9ba29ba4989c92b6ce8bb`
  - نکته: `det_main.onnx` و `det_print.onnx` در این ریپو با نسخه پایتونی `Bina-0.4-Microscopy` تفاوت hash دارند (۲٬۸۵۰٬۰۰۵/۲٬۸۴۹٬۹۸۵ در برابر ۲٬۸۵۸٬۸۶۱)؛ مدل‌های درست برای پیاده‌سازی Rust همان‌های این ریپو هستند. `reader.onnx`, `reader.int8.onnx`, `vocab.json` یکسان‌اند.
  - فایل نمونه `bin/bina-microscopy-linux-x86_64` (۳۱٬۹۰۸٬۰۱۶ بایت sha256 `96816a25...`) باینری آماده لینوکس از همین ریپو است و برای بررسی مرجع مفید است؛ در avakit هسته با engine-sdk ساخته می‌شود.

### ۱۰.۵ Summarize: llm-api و llama
- هر دو هسته `kind: "summarize"`، ورودی `text` و خروجی `text` دارند و از crate مشترک `crates/summarize-common` استفاده می‌کنند: متن بلندتر از `chunk_chars` به تکه‌ها شکسته می‌شود، هر تکه جدا خلاصه می‌شود و خلاصه‌ها در یک درخواست نهایی ادغام می‌شوند (`chunk_text`/`summarize_text`).
- `engines/llm-api`: `base_url` (پیش‌فرض `http://127.0.0.1:11434/v1`)، `model_name` (اجباری در اجرا)، `api_key` (`secret: true`)، `system_prompt` (`multiline: true`)، `temperature`/`max_tokens` و پیشرفته‌های `top_p`، `chunk_chars`، `timeout_seconds`. درخواست HTTP در thread جداگانه است و cancel هر ۱۰۰ms بررسی می‌شود. manifest بلوک `api_model` دارد تا مدل‌های API (endpoint/نام مدل/کلید) از نوار «از API» صفحه `/models` به‌عنوان مدل سفارشی تعریف شوند و هنگام انتخاب مدل، مقادیر همان مدل در params اعمال شود.
- `engines/llama`: مدل manifest `qwen2.5-1.5b-instruct-q4-k-m` (فایل GGUF از HF با sha256/حجم ثبت‌شده؛ دانلود فقط با کلیک کاربر)؛ `system_prompt`، `temperature`، `max_tokens` و پیشرفته‌های `top_p`، `top_k`، `repeat_penalty`، `seed`، `chunk_chars`، `context_size`، `threads`، `gpu_layers`. مدل و backend بین jobها تا وقتی فایل/context/threads/gpu_layers عوض نشود دوباره load نمی‌شوند؛ متن زنده حین تولید با `partial` (provisional) فرستاده می‌شود؛ cancel در هر توکن بررسی می‌شود. اگر ورودی از پنجرهٔ زمینه بزرگ‌تر شود خطای `invalid_input` با پیام کوتاه‌کردن متن یا تغییر `chunk_chars`/`context_size` می‌دهد.
- هیچ‌کدام از این هسته‌ها در کد host/UI نام‌برده نمی‌شوند؛ هر دو از manifest و defaultهای ذخیره‌شدهٔ هر هسته (بخش ۱۱) پارامترهایشان را می‌گیرند.

### ۱۰.۶ Translate: tinytranslate
- هسته `engines/tinytranslate` با `kind: "translate"`، ورودی `text` و خروجی `text` است و از crate `tinytranslate` (git pin به commit `7a5531ca12c0712394664dd7dc9f94d888c9a6c5`، لایسنس Apache-2.0) استفاده می‌کند.
- مدل modular است: `core.ttpack` مشترک و برای هر زبان `<lang>.ttpack` (embedding)، `<lang>_in.ttpack` (encoder) و `<lang>_out.ttpack` (decoder). فایل‌های منبع در GitHub به‌صورت `.ttpack.gz` هستند و ModelManager آن‌ها را باز و بر اساس `git_sha1`/`size` فشرده و `uncompressed_size` تأیید می‌کند.
- مدل پیش‌فرض `fa-de-en` هر ۱۰ فایل `core` و سه زبان `fa`، `de`، `en` را در یک بسته دارد؛ ۷۹ زبان دیگر در manifest به‌عنوان addon تعریف شده‌اند و از صفحه `/models` جداگانه دانلود/حذف می‌شوند. فایل‌های addon در همان پوشهٔ مدل پایه قرار می‌گیرند.
- `load` هسته `core.ttpack` را یک‌بار در `Arc<SharedCore>` کش می‌کند و برای جفت زبان درخواستی `Translator::load_with_core` را می‌سازد؛ نبود بستهٔ زبان با `model_not_found` و پیام «بستهٔ زبان X نصب نیست؛ از صفحه مدل‌ها دانلود کنید» گزارش می‌شود. زبان مبدأ و مقصد برابر `invalid_input` است.
- پارامترها: `source_lang` (پیش‌فرض `fa`) و `target_lang` (پیش‌فرض `en`) با ۸۲ گزینه و `option_labels`، `formality` (`auto|informal|formal|plural_you`)، `speaker_gender` و `addressee_gender` (`auto|female|male`)، `variant` (۰..۷)، `beam` (۱..۸، پیش‌فرض ۴)، `length_penalty` (۰..۲، پیش‌فرض ۰٫۶)، `max_tokens_per_chunk` (۰..۵۱۲، ۰=خودکار)، `html` و `threads` (۱..۱۶). این‌ها به `TranslateOptions.ctrl_mask`/`set_threads` نگاشت می‌شوند.
- خروجی در `end` با `StreamSession` تولید می‌شود: `partial`ها متن ترجمه‌شده تا آن لحظه را به‌صورت provisional می‌فرستند، cancel در هر گام بررسی می‌شود و نتیجهٔ نهایی `{"text", "meta": {"source_lang", "target_lang", "beam", "threads", "model"}}` است.
- مدل‌های سفارشی TinyTranslate (zip/HF) باید `core.ttpack` و برای زبان‌های مورد استفاده هر سه فایل `<lang>.ttpack`، `<lang>_in.ttpack` و `<lang>_out.ttpack` را داشته باشند.

## ۱۱. مدیریت مدل‌ها (`ModelManager`)

- مسیر مدل‌ها: `~/.local/share/avakit/models/<engine-id>/<model-id>/` (یا در manifest `model_dir`).
- منبع فایل‌ها: URL کامل commit-pinned (مثل `https://raw.githubusercontent.com/amirrezamortazavifard/VoxaLocal/8d642644def2aa88ed47908db3bb71163f25b207/models/en-fa.tzf.gz`) یا `file:` محلی برای import.
- فرمت‌ها: هر فایل می‌تواند `.gz` باشد؛ ModelManager (پایتون) قبل از ذخیره decompress می‌کند (`gzip.open`/ماژول `gzip`، تشخیص با magic `[0x1f, 0x8b]`). مدل‌های `.tzf` باید magic `TZF1..TZF5` داشته باشند (صرفاً خواندن ۴ بایت اول در پایتون)؛ اعتبارسنجی کامل مدل (شامل `silero_vad.onnx`) با ارسال `load` آزمایشی به هسته و انتظار `ready` انجام می‌شود، چون host پایتون نمی‌تواند crate Rust `tinyasr` را فراخوانی کند (قانون ۱).
- دانلود با resume (Range), بررسی sha256 و size، نمایش license/commercial_use و هشدار غیرتجاری برای Bina.
- هیچ دانلودی بدون کلیک کاربر انجام نمی‌شود.
- IPv4 در کد hardcode نمی‌شود (مشکل IPv6 فقط این محیط است).

### امکان‌سازی (کارت ۸، پیاده‌سازی‌شده)

- پیاده‌سازی: `python/avakit/infrastructure/model_manager.py` (`ModelManager`، `verify_file`، `verify_stored`، `finalize_source`) و `python/avakit/presentation/routers/models.py`؛ جدول `model_state` در migration 2 و جدول `model_addon_state` در migration 7 (`db.py`).
- مسیر: `<data_dir>/models/<engine-id>/<model-id>/<name>`؛ هر نام از manifest با `is_safe_relative_name` و هر مسیر target با بررسی `resolve()` داخل پوشه مدل اعتبارسنجی می‌شود (symlink به بیرون رد می‌شود).
- وضعیت هر فایل: `present` (وجود فایل)، `verified` (برابر بودن size و sha256 با manifest)، `partial_bytes` (حجم فایل `.part` برای resume)، `problem` (علت ناهمخوانی).
- نوع فایل‌های `.gz`:
  - اگر نام فایل در manifest به `.gz` ختم شود (مثل `assets/en_gb.json.gz` در pokka)، فایل فشرده ذخیره می‌شود و `sha256`/`size` برای فایل فشرده است؛ در صورت وجود `uncompressed_sha256`/`uncompressed_size` محتوای بازشده هم بررسی می‌شود.
  - اگر نام به `.gz` ختم نشود ولی manifest `uncompressed_sha256`/`uncompressed_size` داشته باشد (مثل `en-fa.tzf` در tinyasr که منبع URL آن `.gz` است)، منبع دانلود/import اعتبارسنجی و سپس در مسیر نهایی باز (gunzip) و بر اساس فیلدهای uncompressed تأیید می‌شود.
- دانلود با resume: اگر `.part` وجود داشته باشد درخواست با `Range: bytes=<offset>-` ارسال می‌شود؛ پاسخ 206 با `Content-Range` سازگار ادامه می‌دهد، پاسخ 200 از صفر شروع می‌کند. اگر انتقال ناقص بماند `.part` نگه داشته می‌شود؛ اگر حجم کامل بود ولی sha256 نخورد، `.part` حذف می‌شود.
- API:
  - `GET /api/models` → `{engines, models}` با وضعیت کامل هر مدل، لایسنس، `commercial_use`، حجم، فایل‌ها، `addons` (وضعیت/پیشرفت/فایل‌های هر addon)، `state` و `active`؛ برای مدل‌های API `api_config` (با مقادیر `secret` ماسک‌شده) هم برمی‌گردد.
  - `GET /api/models/{engine_id}/{model_id}` → همان برای یک مدل (400 `invalid_model` برای مدل ناشناخته، 404 `engine_not_found` برای هسته ناشناخته).
  - `POST /api/models/{engine_id}/{model_id}/addons/{addon_id}/download` (`?wait=true` اختیاری) → دانلود addon با همان منطق resume/verify/gzip و ذخیره در پوشهٔ مدل پایه.
  - `DELETE /api/models/{engine_id}/{model_id}/addons/{addon_id}` → حذف فایل‌ها و state همان addon (در حین دانلود فعال → 409 `busy`).
  - `POST /api/models/{engine_id}/{model_id}/download` با body اختیاری `{"file": "<name>"}` → شروع دانلود (فقط با این درخواست صریح)؛ پیش‌فرض در پس‌زمینه و با `?wait=true` تا پایان منتظر می‌ماند. تلاش هم‌زمان دوم → 409 `busy`.
  - `POST /api/models/{engine_id}/{model_id}/import` با `{"file": "<name>", "source_path": "/local/path"}` → کپی از فایل محلی روی همین سیستم.
  - `POST /api/models/{engine_id}/{model_id}/import-upload` (multipart: `name` + `file`) → برای مرورگر روی ویندوز که مسیر لینوکسی ندارد؛ سقف 8 GiB (مستقل از `max_upload_bytes` که فقط آپلودهای ورودی job را محدود می‌کند).
  - `POST /api/models/{engine_id}/{model_id}/import-zip` با `{"source_path": "/path/to/pack.zip"}` → نصب «model pack» از فایل zip؛ برای مسیر محلی روی سرور سقف آپلود اعمال نمی‌شود.
  - `POST /api/models/{engine_id}/{model_id}/import-zip-upload` (multipart: `file`) → همان ولی با آپلود از مرورگر؛ سقف 16 GiB (مطابق سقف model pack).
  - ساختار model pack: فایل‌های manifest این مدل، یا در ریشه zip یا زیر دقیقاً یک پوشه (مثلاً `microscopy/reader.onnx`). هر فایل قبل از قرار گرفتن در جای نهایی با size/sha256 (و قواعد `.gz`) بررسی می‌شود؛ فایل‌های اضافی نادیده گرفته می‌شوند؛ memberهای `..`/absolute نادیده گرفته می‌شوند؛ member رمزگذاری‌شده رد می‌شود؛ سقف‌ها: 4096 فایل، 16 GiB مجموع بازشده، 8 GiB هر فایل. اگر فایلی کم باشد قبل از استخراج با `invalid_model` رد می‌شود. صفحه `/models` بخش «نصب model pack (فایل zip)» را برای هر مدل دارد.
- محل مدل در job: اگر درخواست `model_dir` نداشته باشد و manifest برای `model_id` فایل تعریف کرده باشد، host از `ModelManager` استفاده می‌کند: اگر مدل کامل و تأییدشده باشد `models/<engine>/<model>/` داده می‌شود، در غیر این صورت job با `model_not_found` و پیام راهنما شکست می‌خورد (بدون دانلود خودکار). `params` درخواست با defaultهای manifest و defaultهای ذخیره‌شدهٔ هسته ادغام می‌شود (`effective_params`: manifest ← ذخیره‌شده ← params درخواست)؛ اگر مدل انتخاب‌شده یک مدل API (`source: "api"`) باشد، مقادیر `config` ذخیره‌شدهٔ همان مدل روی params نهایی اعمال می‌شود. پس مراحل pipelineی که params ندارند هم از defaultهای ذخیره‌شده استفاده می‌کنند.
- defaultهای هر هسته: جدول `engine_defaults(engine_id PRIMARY KEY, params_json, updated_at)` در migration 5؛ `GET /api/engines/{engine_id}/defaults` → `{"engine_id", "values"}` (فقط مقادیر ذخیره‌شده، نه defaultهای manifest) و `PUT` با `{"values": {...}}` مقادیر را پس از اعتبارسنجی با schema همان manifest (کلید ناشناخته یا مقدار نامعتبر → 400 `invalid_request`) به‌طور کامل جایگزین می‌کند. مقادیر `secret: true` در پاسخ jobها (REST/WebSocket) و `meta.params` با `***` ماسک می‌شوند ولی هسته مقدار واقعی را می‌گیرد.
- صفحه `/models` (`apps/web/src/pages/ModelsPage.tsx`): کارت «افزودن مدل» (فایل مدل محلی/GGUF، لینک هاگینگ‌فیس، فایل ZIP یا مدل API)، وضعیت هر مدل، نوار پیشرفت، دکمه دانلود/ادامه، جزئیات فایل‌ها (ورود دستی/نصب zip مطابق manifest داخل `<details>`)، نمایش لایسنس و هشدار غیرتجاری، مسیر ذخیره.

### امکان‌سازی (افزودن مدل ساده: هاگینگ‌فیس و ZIP)

- جدول `installed_models` در migration 4 (`db.py`): `(engine_id, model_id)` یکتا، `name`، `source` (`hf`/`zip`/`local`/`api`)، `source_url`، `revision`، `license`، `commercial_use`، `files_json` (فهرست `{name,url,sha256,size,git_sha1}`)؛ migration 6 ستون `config_json` را برای تنظیمات مدل‌های API اضافه می‌کند. `ModelSpec` فیلدهای `source`/`source_url`/`revision`/`custom`/`config` و `ModelFile` فیلد `git_sha1` دارد.
- `ModelManager.models_for(descriptor)` = مدل‌های manifest + مدل‌های ثبت‌شده (در تداخل id، manifest مقدم است). `find_model`، `engine_models`، `/api/models` و `/api/engines` از همین فهرست استفاده می‌کنند؛ مدل‌های سفارشی فایلی هرگز پیش‌فرض نیستند و با `model_id` صریح در jobها کار می‌کنند؛ اگر manifest مدل پیش‌فرضی نداشته باشد، اولین مدل API پیش‌فرض هسته می‌شود (`default_model_id`). `resolve_model_dir` بدون تغییر از `find_model` استفاده می‌کند.
- کلاینت هاگینگ‌فیس (`infrastructure/huggingface.py`): `parse_hf_url` (ریشه مخزن، `/tree/<rev>/<folder>`، `/blob|resolve/<rev>/.../file`، فرم کوتاه `owner/repo`)؛ `resolve_revision` (پین به commit sha + لایسنس کارت مدل)؛ `commercial_use_for_license` (لایسنس‌های شناخته‌شده: `cc-by-nc*` → غیرتجاری، مجوزهای آزاد مثل apache-2.0/mit/cc-by-4.0/gpl → تجاری، بقیه → نامشخص)؛ `preview` با tree API (`recursive=true`): نام نسبی، size، برای LFS `sha256 = lfs.oid` و برای بقیه `git_sha1 = oid`، URLهای `resolve/<commit>/<path>`؛ فایل‌های مخفی/`__MACOSX`/مسیر ناامن حذف می‌شوند؛ سقف ۲۰۴۸ فایل و ۳۲GiB. `endpoint` از `Settings.hf_endpoint`/`AVAKIT_HF_ENDPOINT` می‌آید (پیش‌فرض `https://huggingface.co`). فقط مخازن عمومی؛ خطای 401/403 → `invalid_model` با پیام gated، 404 → `model_not_found`.
- `POST /api/models/hf/preview` (`{url}`) → `{repo, revision, commit, subdir, suggested_model_id, license, commercial_use, files, total_bytes}` بدون نوشتن دیسک.
- `POST /api/models/hf/install` (`{url, engine_id, model_id, name?}`, `?wait=true`) → `install_hf` فایل‌ها را با URLهای pinشده و `commercial_use` استنتاج‌شده از لایسنس ثبت می‌کند و `download_model` (همان مسیر resume/sha256/state) دانلود را انجام می‌دهد؛ خطا → state `error` و تلاش مجدد با `POST /api/models/{engine}/{model}/download`.
- `POST /api/models/install-zip` (`{engine_id, model_id?, source_path, name?}`) و `install-zip-upload` (multipart) → `install_zip_model`: استخراج zip پوشه مدل (ریشه یا یک پوشه بالایی) با قوانین امنیتی model pack، محاسبه sha256 هنگام استخراج، خواندن اختیاری `model.json` در ریشه مدل (`id`/`name`/`engine`/`license`/`commercial_use`؛ اگر `engine` با هسته نخواند خطا)، ثبت به‌عنوان مدل سفارشی. فایل‌های مخفی/`__MACOSX`/`..` رد می‌شوند.
- `POST /api/models/install-file` (`{engine_id, model_id?, source_path, name?}`) و `install-file-upload` (multipart: `file`, `engine_id`, `model_id?`, `name?`) → `install_local_file`: نصب یک فایل مدل محلی (مثلاً یک فایل `.gguf` برای هسته خلاصه‌سازی) بدون نیاز به zip؛ فایل در `<models>/<engine>/<model_id>/` کپی می‌شود، نام فایل امن‌سازی و `model_id` در صورت خالی بودن از نام فایل ساخته می‌شود (`source: "local"`)، و sha256/حجم در فهرست فایل‌های مدل ثبت می‌شود. سقف هر فایل 8 GiB است و به `max_upload_bytes` (محدودیت آپلود ورودی jobها) وابسته نیست.
- `POST /api/models/install-api` (`{engine_id, model_id?, name?, config}`) → `install_api_model`: فقط برای هسته‌ای که `api_model` در manifest دارد؛ کلیدهای `config` باید زیرمجموعهٔ `api_model.params` بوده و با schema همان پارامترها اعتبارسنجی شوند، فیلدهای `required` نباید خالی باشند، و مقادیر در `config_json` با `source: "api"` و `files: []` ذخیره می‌شوند. مدل بلافاصله `complete`/`installed` است، در `/api/models` و `/api/engines` ظاهر می‌شود و هنگام job params آن روی manifest/ذخیره‌شده/درخواست اعمال می‌شود.
- `DELETE /api/models/{engine_id}/{model_id}` فقط برای مدل سفارشی: حذف پوشه + ردیف ثبت + `model_state`؛ برای مدل manifest → 400 `invalid_request`.
- `PATCH /api/models/{engine_id}/{model_id}` (`{commercial_use?: bool|null, license?: string|null}`؛ فقط فیلدهای فرستاده‌شده عوض می‌شوند) — ویرایش نوع استفاده/لایسنس فقط برای مدل سفارشی؛ مدل manifest → 400 `invalid_request`.
- نمایش «نوع استفاده»: `ModelStatus.commercial_use` (`true` تجاری / `false` غیرتجاری / `null` نامشخص) در `/api/models` و `/api/engines` برمی‌گردد. صفحه `/models` مدل‌ها را اول بر اساس بخش (`kind`: گفتار به متن / متن به گفتار / حذف نویز / تشخیص متن تصویر) و داخل هر بخش بر اساس نوع استفاده (تجاری / غیرتجاری / نامشخص) گروه‌بندی می‌کند؛ فیلتر نوع استفاده هم دارد؛ برای مدل سفارشی، نوع استفاده از همان کارت قابل تغییر است. انتخابگر هسته/مدل در صفحه‌های بخش هم نوع استفاده هر مدل را نشان می‌دهد (`EngineSelect`) و `ModelWarning` هشدار غیرتجاری/نامشخص را نمایش می‌دهد.
- تأیید فایل: `verify_file`/`_verify_source` اگر `sha256` نباشد و `git_sha1` باشد، git blob sha1 (`blob <size>\0<content>`) را بررسی می‌کنند؛ `crates/engine-protocol` فیلد اختیاری `git_sha1` را در `ModelFile` می‌پذیرد.

## ۱۲. UI

- اپ React در مرورگر (`http://localhost:<port>`) با HTTP REST و WebSocket به FastAPI وصل می‌شود.
- صفحه‌ها: `/stt`, `/denoise`, `/tts`, `/ocr`, `/summarize`, `/translate`, `/pipelines`, `/library`, `/models`, `/settings`, `/notices`.
- `/notices`: فهرست اجزای `LICENSE_NOTICES.md` و فایل‌های لایسنس PDFium/pypdfium2 (از `GET /api/notices` و `GET /api/notices/file?path=...`).
- هر صفحه بخش: انتخاب هسته و مدل ← ورودی (میکروفون مرورگر با `getUserMedia` یا فایل یا «دریافت از Library») ← اجرا/لغو و progress ← خروجی ← «ارسال به…».
- فرم تنظیمات هر هسته از `params` در manifest ساخته می‌شود و دکمهٔ «ذخیره به‌عنوان پیش‌فرض» مقادیر فرم را با `PUT /api/engines/{id}/defaults` ذخیره می‌کند؛ بارگذاری صفحه defaultهای ذخیره‌شده را روی defaultهای manifest سوار می‌کند.
- همه متن‌ها RTL-aware با `dir="auto"` و فونت Vazirmatn داخل برنامه.
- صفحه OCR: تصویر با کادر خطوط، متن قابل ویرایش RTL، کلیک روی کادر خط را highlight کند، هشدار ثابت جدول‌ها و نمادهای `+ < >`.
- صفحه Denoise: پخش A/B، دو waveform، خروجی WAV.
- صفحه Translate: انتخاب زبان مبدأ/مقصد با نام‌های خوانا و دکمهٔ جابه‌جایی، فرم کامل پارامترها، ورودی متن یا Artifact متنی، نمایش partial، خروجی قابل ویرایش با کپی/دانلود TXT/JSON و «ارسال به…»؛ در صورت نصب‌نبودن addon زبان انتخاب‌شده، هشدار با لینک `/models` نمایش داده می‌شود.

## ۱۳. محل داده‌های کاربر

`~/.local/share/avakit/` (یا `$XDG_DATA_HOME/avakit/`):
- `engines/<id>/engine.json` — manifest هسته‌ها
- `models/<engine-id>/<model-id>/` — فایل‌های مدل
- `artifacts/` — فایل‌های Artifact
- `avakit.db` — SQLite (artifacts، pipelines، settings، history، installed_models، engine_defaults، model_state، model_addon_state)
- `logs/` — لاگ برنامه و stderr هسته‌ها
- `uploads/` — فایل‌های آپلودشده از مرورگر
- `tmp/` — فایل‌های موقت (PDF رندرشده، آپلود در حال انجام) که پس از پایان job پاک می‌شوند
- `bin/ffmpeg[.exe]` — ffmpeg استخرج‌شده از باینری باندل‌شده (در نسخهٔ منبعی از `AVAKIT_FFMPEG_BIN` یا `PATH` استفاده می‌شود)
- `bundle_state.json` — شناسهٔ باندل و فهرست فایل‌های مدیریت‌شده برای همگام‌سازی افزایشی نسخه‌های بعدی؛ در حالت frozen، `engines/` و `bin/` و `licenses/` از منابع داخلی اجرایی (بر اساس `bundle.json`) با کپی اتمیک به‌روزرسانی می‌شوند و موتورهای سفارشی حذف نمی‌شوند. مدل‌ها هرگز باندل نمی‌شوند.

## ۱۴. build scriptها و دانلودهای وابسته (لینوکس، تأیید از سورس همان نسخه)

| crate | دانلود زمان build؟ | از کدام URL | دادن فایل محلی |
|---|---|---|---|
| `sherpa-onnx-sys 2.0.4` | **بله** (feature پیش‌فرض `static`) | `https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.4/sherpa-onnx-v2.0.4-linux-x64-static-lib.tar.bz2` (۲۵٬۴۱۷٬۷۶۱ بایت؛ sha256 `26b2dcc7d07885bf3d0662c656bd6f8bdd24f83dad024fead68b1571aba052ed`) | `SHERPA_ONNX_ARCHIVE_DIR=/پوشه` (فایل tar.bz2 با همین نام) یا `SHERPA_ONNX_LIB_DIR=/پوشه/lib` (پس از استخراج)؛ یا قرار داشتن فایل tar در `target/sherpa-onnx-prebuilt/` |
| `ort-sys 2.0.0-rc.15` | **بله** (feature `download-binaries`) | `https://cdn.pyke.io/0/pyke:ort-rs/ms@1.31.0/x86_64-unknown-linux-gnu.tar.lzma2` (۱۰٬۷۴۴٬۴۱۷ بایت؛ sha256 `02aac0d3b4927026292088986d7a377c657c88761b1c068be217a67b35447678`) | `ORT_LIB_PATH=/پوشه` (یا `ORT_LIB_LOCATION`) حاوی `libonnxruntime.a`؛ یا کش از قبل پر در `~/.cache/ort.pyke.io/dfbin/x86_64-unknown-linux-gnu/<sha256>/` (با `ORT_CACHE_DIR` قابل تغییر) |
| `opusic-sys 0.7.7` (اگر استفاده شود) | خیر — سورس `opus/` (۳۰MB) با `cmake` بیلد می‌شود | — | — |
| `llama-cpp-sys-2 0.1.161` | خیر — سورس llama.cpp همراه crate است و با `cmake` کامپایل می‌شود | — | نیازمند `cmake`، کامپایلر C++ و `clang`/`libclang-dev`؛ اولین build چند دقیقه طول می‌کشد |
| `pdfium-render 0.9.8` | خیر (feature `bindings`/`static` غیرفعال)؛ در نسخه ۱ جای آن `pypdfium2` پایتونی است | — | — |
| `tinyasr` (vendor VoxaLocal `8d642644`) | خیر (`build.rs` ندارد) | — | — |
| `pokka-core 1.0.5` (git `bgub/pokka` `13eb32da`) | خیر (`build.rs` ندارد؛ CUDA فقط در runtime با `dlopen("libcuda.so.1")` بارگذاری می‌شود) | — | — |
| `cpal`/`alsa-sys` | در نسخه ۱ استفاده نمی‌شوند (ضبط میکروفون در مرورگر است) | — | — |
| `rusqlite` (feature `bundled`) | خیر — SQLite داخل crate با `cc` کامپایل می‌شود (در نسخه ۱ host پایتون از `sqlite3` استفاده می‌کند) | — | — |

محتویات آرشیو `ort` (تأیید از ریپوی `pykeio/ort-artifacts` commit `a756c60595a74b4dc286b89bcdf81a76f43df8fd`: `src/build.ts` خطوط ۴۲۵-۴۳۶ و `src/static-build/CMakeLists.txt` خطوط ۲۰۰-۲۰۳): آرشیو یک tar.lzma2 است که محتوای `artifact/onnxruntime/lib/` را در ریشه (هم‌سطح، بدون پوشه تو‌در‌تو) بسته‌بندی می‌کند؛ فایل اصلی با `install(FILES ... RENAME libonnxruntime.a TYPE LIB)` به `libonnxruntime.a` نام‌گذاری شده است (در ویندوز `onnxruntime.lib`). در `ort-sys/build/static_link/mod.rs` خط ۱۱۶-۱۱۹ اگر `libonnxruntime.a` در پوشه موجود باشد، `libonnxruntime.a` استاتیک لینک می‌شود؛ بنابراین `ORT_LIB_PATH` باید پوشه‌ای شامل `libonnxruntime.a` باشد (اگر آرشیو را باز کنید، فایل در ریشه آن قرار دارد). برای تأیید عملی، دانلود و باز کردن آرشیو در کارت ۳ انجام می‌شود (قبل از دانلود اجازه گرفته می‌شود).

## ۱۵. باینری‌های انتشار (Release)

- نسخهٔ انتشار در فایل ریشهٔ `VERSION` نگهداری می‌شود و با نسخهٔ `python/pyproject.toml`، `avakit.__version__` و نسخهٔ FastAPI هم‌خوان است؛ نسخهٔ manifest و ENGINE_VERSION موتورها مستقل و همان `0.1.0` است.
- ورودی خط فرمان `avakit-core` (`python/avakit/cli.py` و `__main__.py`): `--host`، `--port`، `--data-dir` (مانند `AVAKIT_DATA_DIR`؛ داده در `<dir>/avakit`)، `--token`، `--log-level`، `--version` و `--check` (بررسی pypdfium2/Pillow، اجرای ffmpeg، وجود موتورها و manifestها).
- `python/packaging/` شامل اسکریپت‌های دانلود و بررسی SHA-256 وابستگی‌های ساخت (`fetch_deps.py` و `release_deps.json`)، ساخت خروجی تک‌فایلی PyInstaller (`build_release.py` و `avakit-core.spec`)، تست دود (`smoke_test.py`) و جمع‌آوری/بررسی assetهای ریلیز (`assemble_release.py`) است. خروجی‌های سه پلتفرم Linux x86_64 (Ubuntu 24.04، glibc 2.39)، Windows x86_64 و macOS arm64 (macOS 13.4+) هستند.
- در اولین اجرای باینری frozen، منابع `sys._MEIPASS/bundled` (`engines/<id>/`، `bin/ffmpeg[.exe]` و `licenses/`) بر اساس `bundle.json` با کپی اتمیک در پوشهٔ داده همگام می‌شوند؛ `AVAKIT_FFMPEG_BIN` اولویت دارد، سپس `<data_dir>/bin/ffmpeg[.exe]` و سپس `PATH`.
- `.github/workflows/release.yml` روی تغییرات `main` (در صورت نبودن ریلیز) و `workflow_dispatch` سه باینری را می‌سازد، smoke test می‌کند و پس از موفقیت همه، تگ/ریلیز `v<VERSION>` را با assetهای `avakit-core-<version>-<platform>[.exe]`، `LICENSE`، `LICENSE_NOTICES.md` و `SHA256SUMS` منتشر می‌کند. باینری‌ها امضای تجاری ندارند (macOS فقط ad-hoc).
