# استفاده از avakit-core در رابط‌های دیگر

این ریپو هسته و API آواکیت است و می‌تواند مستقیماً توسط هر رابط دیگری (اپ دسکتاپ ویندوز، CLI، موبایل، …)
مصرف شود. دو راه اصلی وجود دارد:

## ۱. استفاده از API محلی (HTTP + WebSocket)

هسته یک سرویس FastAPI است که روی `127.0.0.1` اجرا می‌شود و همهٔ قابلیت‌ها را از طریق HTTP و WebSocket
ارائه می‌دهد. رابط جدید فقط باید با همین API حرف بزند؛ مسیرها و پروتکل تغییر نمی‌کنند.

```python
from avakit.config import Settings
from avakit.main import create_app

app = create_app(settings=Settings(port=8765), token="...", token_provided=True)
# uvicorn avakit.main:create_app --factory --port 8765
```

نکته‌ها:

- **باینری انتشار:** برای هر پلتفرم (Linux x86_64، Windows x86_64، macOS arm64) یک فایل اجرایی واحد `avakit-core` (`avakit-core.exe` در ویندوز) در GitHub Releases منتشر می‌شود که هاست پایتون، همهٔ موتورها، `pypdfium2`/Pillow و ffmpeg استاتیک را در خود دارد. اجرا با `avakit-core --host 127.0.0.1 --port 8765 --data-dir <base>` (یا `--check` برای بررسی سلامت و `--version`)؛ داده‌ها در `<base>/avakit` قرار می‌گیرند. مدل‌ها داخل باینری نیستند و با کلیک کاربر/API نصب می‌شوند. جزئیات در `docs/architecture.md` §۱۵ و `docs/releases/v0.0.1.md`.
- **داده‌ها:** پوشهٔ داده با `Settings(data_dir=...)` یا `AVAKIT_DATA_DIR` قابل تنظیم است؛ ساختار آن
  `engines/`، `models/`، `artifacts/`، `logs/` و `avakit.db` است. هر رابط می‌تواند پوشهٔ دادهٔ خودش را بدهد.
- **ffmpeg:** مسیر ffmpeg به ترتیب `AVAKIT_FFMPEG_BIN`، `<data_dir>/bin/ffmpeg[.exe]` (استخراج‌شده در باینری انتشار) و `PATH` انتخاب می‌شود.
- **توکن:** همهٔ `/api/*`ها به‌جز `/api/health` توکن `X-Avakit-Token` (یا `?token=` برای URLهای مدیا و
  WebSocket) می‌خواهند. `create_app` در حالت `token_provided=False` توکن را از `AVAKIT_TOKEN` یا تصادفی می‌سازد.
- **مسیرهای اصلی:** `/api/health`، `/api/engines`، `/api/engines/{id}`، `/api/engines/{id}/defaults` (GET/PUT
  مقادیر پیش‌فرض params هر هسته)، `/api/jobs`، `/api/jobs/{id}`،
  `/api/jobs/{id}/cancel`، `/api/artifacts`، `/api/models`، `/api/models/{engine}/{id}/download`،
  `/api/models/hf/preview`، `/api/models/hf/install`، `/api/models/install-zip`،
  `/api/models/install-file` (و نسخه‌های `-upload` برای مرورگر)، `/api/models/install-api` (تعریف مدل API برای
  هسته‌های دارای `api_model`)، `/api/models/{engine}/{id}/addons/{addon_id}/download` و `DELETE` همان مسیر
  (بسته‌های addon مثل زبان‌های ترجمه)، `/api/uploads`،
  `/api/settings`، `/api/pipelines`، `/api/pipelines/{id}/run`، `/api/pipeline-runs/{run_id}`.
  پایپ‌لاین‌ها گراف `nodes`/`edges` هستند (ورودی قدیمی `steps` هم پذیرفته می‌شود و `steps` فقط نمای
  نودهای هسته است). نودهای گراف علاوه بر هسته‌ها می‌توانند `kind: "input"` یا `kind: "output"` با
  `label` و `ports: [{id, label, type}]` باشند. هر ورودی `/run` می‌تواند `node_id` و `port` داشته باشد؛
  ورودی بدون هدف برای سازگاری با درخواست‌های خطی به ریشهٔ سازگار می‌رسد. رکورد اجرا برای هر نود
  `node_id` و وضعیت `pending/running/done/error/skipped/cancelled` و `error_node_id` را دارد،
  خروجی‌های پورت‌های نود خروجی در `outputs` (`node_id`, `port`, `type`, `artifact_id`) می‌آیند و
  رویدادهای `pipeline://step` هم `node_id` را همراه دارند.
- **WebSocketها:** `/ws` (رویدادهای `job://*`، `pipeline://*`، `engine://status`) و `/ws/mic` (ورودی
  زندهٔ میکروفون؛ PCM خام f32le مونو و دستورهای `start`/`end`/`cancel`).
- **فرمت نتیجه:** پاسخ خطاها همیشه `{"code": "...", "message": "..."}` است.

`create_app` پارامترهای `extra_routers` (برای افزودن مسیرهای مخصوص رابط، مثل `/api/notices`) و
`static_dir` (برای سرو یک SPA ساخته‌شده) را هم می‌پذیرد.

جزئیات کامل مسیرها در `docs/architecture.md` (§API) و قرارداد رویدادها/پیام‌ها در `docs/protocol.md` است.

## ۲. استفادهٔ مستقیم از هسته‌ها (Engine Protocol v1)

هر هسته یک پروسهٔ جدا (sidecar) با یک فایل `engine.json` است که با Engine Protocol v1 روی stdin/stdout
حرف می‌زند (فریم‌های length-prefixed، پیام‌های `hello`/`load`/`start`/`audio_in`/`text_in`/`file_in`/`end`/
`result`/`audio_out`/`done`/`cancelled`/`error`). رابط‌های غیرپایتونی می‌توانند:

- باینری‌های ساخته‌شدهٔ `engine-<id>` را همراه `engine.json` در پوشهٔ `engines` یک host یا هر برنامهٔ دیگری
  اجرا کنند و مستقیماً با آن‌ها طبق `docs/protocol.md` حرف بزنند؛
- یا crateهای Rust این ریپو را استفاده کنند:
  - `engine-protocol` — encode/decode پیام‌ها، manifest (`engine.json`) و کدهای خطا؛
  - `engine-sdk` — پیاده‌سازی `Engine` را به یک پروسهٔ sidecar کامل (reader/writer/inference thread، cancel،
    خطاها، CPU check) تبدیل می‌کند؛
  - `fa-text` — نرمال‌سازی متن فارسی، ارقام و تاریخ جلالی؛
  - `summarize-common` — تکه‌کردن متن و اجرای map-reduce برای هسته‌های `summarize`.

بخش خلاصه‌سازی (`kind: "summarize"`) دو هسته دارد: `llm-api` (هر API سازگار با OpenAI از جمله سرور محلی؛
فقط هنگام اجرای job با URL تنظیم‌شدهٔ کاربر شبکه را صدا می‌زند؛ مدل‌های آن را می‌توان با `POST /api/models/install-api`
به‌صورت مدل API تعریف کرد) و `llama` (llama.cpp داخلی با مدل GGUF که با کلیک کاربر از صفحه `/models` دانلود می‌شود).
بخش ترجمه (`kind: "translate"`) هستهٔ `tinytranslate` را با مدل پیش‌فرض `fa-de-en` و بسته‌های زبان addon دارد؛
فایل‌های مدل نیز فقط با کلیک کاربر از صفحه `/models` (یا endpointهای addon) دانلود می‌شوند.

ساخت هسته‌ها (بدون اینترنت با آرشیوهای native؛ جزئیات در `docs/architecture.md` §۱۴):

```bash
SHERPA_ONNX_ARCHIVE_DIR=... ORT_LIB_PATH=... ./install-engines.sh tinyasr pokka dpdfnet bina llm-api llama tinytranslate
# یا فقط build:
cargo build --release -p engine-echo
```

خروجی هر هسته در `<data_dir>/engines/<id>/` قرار می‌گیرد و در شروع host (یا با `POST /api/engines/scan`)
شناخته می‌شود. هستهٔ جدید فقط با گذاشتن `engine.json` و باینری‌اش اضافه می‌شود و نیازی به تغییر کد host
یا UI ندارد (`docs/add-engine.md`).

## ۳. مدل‌ها و لایسنس

- مدل‌ها در git نیستند؛ URL، حجم و SHA-256 هر فایل در `engine.json` همان هسته است و فقط با کلیک کاربر
  دانلود می‌شوند. پس از نصب، برنامه بدون اینترنت کار می‌کند (به‌جز هسته `llm-api` که در صورت استفاده، درخواست
  HTTP به سرور OpenAI-compatible تنظیم‌شدهٔ کاربر می‌فرستد).
- لایسنس کد GPL-3.0-or-later است؛ noticeهای اجزای core در `LICENSE_NOTICES.md` این ریپو آمده‌اند.
  هستهٔ OCR باینا با لایسنس CC BY-NC 4.0 (غیرتجاری) جدا از توزیع GPL ارائه می‌شود.
