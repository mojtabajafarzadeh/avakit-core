# افزودن هسته جدید

هدف: افزودن یک هسته (STT/TTS/Denoise/OCR/Summarize یا هر نوع دیگر) **فقط با یک پوشه و `engine.json`** بدون تغییر در کد host یا UI.

## ۰. چه چیزی لازم است
- یک پروسه اجرایی که Engine Protocol v1 را پیاده می‌کند (`docs/protocol.md`).
- یک پوشه با این ساختار:

```
my-engine/
├── engine.json      # manifest
├── engine-my-engine       # (یا هر نامی که engine.json.exec می‌گوید؛ در لینوکس binary یا اسکریپت با اجازه اجرا)
└── (فایل‌های پشتیبانی/مدل اگر لازم است)
```

## ۱. ساخت manifest

`engine.json` را با `protocol: 1` و `id` یکتا (فقط `a-z`, `0-9`, `-`) بسازید:

```json
{
  "protocol": 1,
  "id": "my-engine",
  "version": "0.1.0",
  "kind": "stt",
  "exec": "engine-my-engine",
  "accepts": [{"type": "audio", "rate": 16000, "channels": 1}],
  "produces": ["text"],
  "streaming": true,
  "languages": ["fa", "en"],
  "models": [
    {
      "id": "my-model",
      "default": true,
      "files": [
        {"name": "my-model.bin", "url": "https://example.com/my-model.bin", "sha256": "…", "size": 12345}
      ],
      "license": "GPL-3.0-or-later",
      "commercial_use": true
    }
  ],
  "params": {
    "threads": {"type": "integer", "default": 4, "min": 1, "max": 16}
  }
}
```

نکات:
- `kind` نوع صفحه/دسته UI را مشخص می‌کند: `stt` | `tts` | `denoise` | `ocr` | `summarize` | `translate`.
- `accepts[].type` یکی از نوع‌های Artifact است: `audio` | `text` | `image` | `pdf`. Router فهرست «ارسال به…» را از همین می‌سازد. هسته OCR فقط `image` را اعلام می‌کند؛ اگر کاربر PDF بدهد، host پایتون به صورت عمومی (بر اساس `accepts`) PDF را با `pypdfium2` در ۲۰۰ DPI به تصویر رندر می‌کند (بخش ۶.۳ `docs/architecture.md`).
- `accepts[]` با `"optional": true` (فقط برای `audio`): ورودی مرجع اختیاری در کنار ورودی اصلی (مثل voice cloning در pokka: `{"type":"audio","rate":24000,"channels":1,"optional":true}`). این ورودی هسته را مقصد «ارسال به…» نمی‌کند، در `/ws/mic` قابل استفاده نیست و به ۵ ثانیه محدود می‌شود. host فایل را با نرخ اعلام‌شده decode می‌کند و به ترتیب ورودی‌ها به هسته می‌فرستد.
- `params` را UI به‌صورت خودکار به فرم تبدیل می‌کند: `type` یکی از `integer` | `number` | `string` | `boolean` | `enum`؛ برای `enum` فیلد `options` و اختیاری `option_labels` (نگاشت مقدار به نام خوانا مثل نام زبان‌ها)؛ برای عددی `min`/`max`. فیلدهای اختیاری `label` (برچسب نمایشی)، `description` (راهنمای زیر فیلد)، `advanced: true` (نمایش در بخش بازشونده «تنظیمات بیشتر»)، `multiline: true` (برای رشته‌های چندخطی مثل پرامپت اولیه؛ textarea تمام‌عرض)، `secret: true` (برای کلید API؛ ورودی رمز عبور و ماسک‌شدن مقدار با `***` در پاسخ jobها/WebSocket و `meta.params` آرتیفکت، در حالی که هسته مقدار واقعی را می‌گیرد)، `load: true` (پارامتری که هسته در پیام `load` می‌خواند؛ فقط همین پارامترها در مقایسهٔ بارگذاری مجدد ملاک‌اند و تغییر پارامترهای دیگر مثل زبان یا پرامپت باعث `load` دوباره نمی‌شود) و `choices_from` (`{"from":"model_files","prefix":"voices/presets/","suffix":".safetensors"}`: پیشنهاد مقدار از نام فایل‌های مدل انتخاب‌شده، مثل فهرست صداهای pokka) هم پشتیبانی می‌شوند.
- مدل manifest می‌تواند `addons` (گروه‌های دانلود اختیاری با `id`، `name` و `files`) هم داشته باشد؛ فایل‌های addon در همان پوشهٔ مدل پایه ذخیره می‌شوند و نباید با فایل‌های اصلی یا همدیگر تداخل کنند. هسته‌ها از وضعیت addon در `ModelStatus.addons` و endpointهای `/addons/{id}/download` و `DELETE /addons/{id}` استفاده می‌کنند (نمونه: بسته‌های زبان `tinytranslate`). مدل سفارشی TinyTranslate باید `core.ttpack` و برای هر زبان هر سه فایل `<lang>.ttpack`، `<lang>_in.ttpack` و `<lang>_out.ttpack` را داشته باشد.
- کاربر می‌تواند مقادیر پیش‌فرض هر هسته را ذخیره کند: `GET/PUT /api/engines/{id}/defaults` (بدنه `{"values": {...}}`، کلیدهای ناشناخته/مقدار نامعتبر → 400). این مقادیر در جدول `engine_defaults` (migration 5) می‌مانند، روی defaultهای manifest سوار می‌شوند و params صریح job آن‌ها را override می‌کند؛ مراحل pipeline که params ندارند و اجرای صفحه‌های بخش با فیلدهای دست‌نخورده از همین مقادیر استفاده می‌کنند.
- مدل‌ها نباید داخل git بروند؛ فقط `url`، `sha256` (و برای فایل‌های کوچک بدون sha256، `git_sha1`) و `size` در manifest ثبت می‌شوند. URL باید به commit/tag پایدار اشاره کند نه `main`.
- دو راه ساده برای نصب مدل روی صفحه `/models` بدون دست‌زدن به manifest:
  - **لینک هاگینگ‌فیس:** `POST /api/models/hf/preview` با `{"url": "https://huggingface.co/<owner>/<repo>/tree/<rev>/<folder>"}` (یا ریشه مخزن) فهرست فایل‌ها را برمی‌گرداند و `POST /api/models/hf/install` با `{"url","engine_id","model_id"}` آن را دانلود، تأیید و به‌عنوان مدل نصب‌شده برای هسته ثبت می‌کند. فایل‌ها به commit پین می‌شوند؛ LFS با sha256 و بقیه با git blob sha1 تأیید می‌شوند. فقط مخازن عمومی.
  - **فایل ZIP:** `POST /api/models/install-zip` (`{"engine_id","model_id?","source_path"}`) یا `POST /api/models/install-zip-upload` (multipart: `file`, `engine_id`, `model_id?`) یک zip از محتویات پوشه مدل (در ریشه یا زیر یک پوشه بالایی) را در `<models>/<engine>/<model_id>/` باز می‌کند و با sha256 ثبت می‌کند. `model.json` اختیاری در ریشه مدل می‌تواند `{"id","name","engine","license","commercial_use"}` داشته باشد.
  - مدل ثبت‌شده در جدول `installed_models` (migration 4) ذخیره می‌شود، در `/api/models` و `/api/engines` دیده می‌شود و در jobها با `model_id` قابل استفاده است؛ `DELETE /api/models/{engine_id}/{model_id}` فقط همین مدل‌های سفارشی را حذف می‌کند. برای HF، نوع استفاده (`commercial_use`) از روی لایسنس کارت مدل حدس زده می‌شود (لایسنس ناشناخته → `null` = نامشخص) و با `PATCH /api/models/{engine_id}/{model_id}` (`{"commercial_use": true|false|null, "license": "..."}`) برای مدل سفارشی قابل تنظیم است؛ مدل‌های manifest نوع استفاده را از فیلد `commercial_use` همان manifest می‌گیرند.
- مدل‌های manifest هم می‌توانند به صورت **model pack** (فایل zip) از صفحه `/models` نصب شوند: `POST /api/models/{engine_id}/{model_id}/import-zip` با `{"source_path": "..."}` یا `import-zip-upload` با آپلود فایل. فایل‌های manifest مدل باید در ریشه zip یا زیر دقیقاً یک پوشه باشند؛ هر فایل با `size`/`sha256` بررسی می‌شود.
- **مدل‌های API (بدون فایل):** اگر هسته در manifest خود بلوک اختیاری `api_model` را اعلام کند، کاربر می‌تواند از تب «از API» در کارت «افزودن مدل» صفحه `/models` مدلی را که روی یک API در دسترس است به‌عنوان مدل سفارشی همان هسته تعریف کند:
  ```json
  "api_model": {
    "params": ["base_url", "model_name", "api_key"],
    "required": ["base_url", "model_name"],
    "id_from": "model_name",
    "url_param": "base_url"
  }
  ```
  `params` نام پارامترهای موجود در `manifest.params` است که یک مدل API را توصیف می‌کنند (UI فرم افزودن مدل را از روی schema همان پارامترها می‌سازد)؛ `required` فیلدهای الزامی غیرخالی است؛ `id_from` (اختیاری) برای پیشنهاد `model_id` از یکی از فیلدها و `url_param` (اختیاری) برای نمایش آدرس به‌عنوان منبع مدل استفاده می‌شود. مقادیر با `POST /api/models/install-api` (`{"engine_id","model_id?","name?","config":{...}}`) اعتبارسنجی و در `installed_models.config_json` (migration 6، `source: "api"`) ذخیره می‌شوند؛ مقادیر `secret: true` در پاسخ‌های API با `***` ماسک می‌شوند. مدل API بلافاصله `complete`/`installed` است و مثل مدل‌های دیگر در `/api/models`، `/api/engines` و انتخابگر مدل صفحه‌ها دیده می‌شود. هنگام اجرای job با آن مدل، مقادیر `config` روی params نهایی (manifest ← ذخیره‌شده ← درخواست) اعمال می‌شوند تا endpoint/نام مدل/کلید همان مدل استفاده شود؛ اگر manifest هیچ مدل پیش‌فرضی نداشته باشد، اولین مدل API مدل پیش‌فرض هسته می‌شود. هسته فقط باید این مقادیر را از `params` در `load`/`start` بخواند (نمونه: `engines/llm-api`) و نیازی به تغییر کد host/UI برای هسته‌های جدید نیست.

## ۲. پیاده‌سازی پروسه

ساده‌ترین راه: استفاده از `engine-sdk` (Rust) که حلقه اصلی و framing را انجام می‌دهد:

```rust
use engine_sdk::{run, Engine, EngineContext, Result};

struct MyEngine { /* state */ }

impl Engine for MyEngine {
    fn load(&mut self, ctx: &EngineContext) -> Result<()> {
        // load model from ctx.model_id / ctx.model_dir / ctx.params
        Ok(())
    }
    fn start(&mut self, job: JobContext) -> Result<()> { Ok(()) }
    fn audio(&mut self, job: &JobContext, pcm: &[f32], rate: u32) -> Result<()> { Ok(()) }
    fn end(&mut self, job: &JobContext) -> Result<()> { Ok(()) }
    fn cancel(&mut self, job: &JobContext) -> Result<()> { Ok(()) }
}

fn main() {
    run(MyEngine::default());
}
```

یا مستقیماً با `crates/engine-protocol` (`read_frame`/`write_frame` و typeهای `Message`) پروتوکل را پیاده کنید. ترتیب پیام‌ها:
1. نوشتن `hello` در stdout (`protocol: 1`, `id` و `version` برابر manifest).
2. خواندن `load` و پاسخ `ready` (اختیاری `output_rate`).
3. برای هر job: `start` → پیام‌های ورودی (`audio_in`/`text_in`/`file_in`) → `end` → `partial`/`progress`/`audio_out` → `result` → `done`.
4. پاسخ به `cancel` برای job فعال دقیقاً با `cancelled` (نه `done`). هر job دقیقاً یک پیام پایانی دارد: `done`، `cancelled` یا `error`. استثناهای race: اگر job پیش از رسیدن `cancel` تمام شده باشد، همان پیام پایانی قبلی (`done`/`error`) معتبر است؛ و `cancel` برای job تمام‌شده یا ناشناخته بی‌صدا نادیده گرفته می‌شود، فقط یک خط log روی stderr (`docs/protocol.md` بخش ۴).
5. پاسخ به `shutdown` یا EOF با خروج کد ۰.
6. متن، `segments` و `lines` همیشه در payload JSON هستند: `text_in` → `{"text": "..."}`، `partial` → `{"committed": "...", "provisional": "..."}`، `result` → `{"text": "...", "segments": [...], "lines": [...], "meta": {...}}`. اگر payload نتیجه > 8MB است، آن را به چند `result` با `chunk` پیوسته از 0 و `final: true` در آخری تقسیم کنید.

قواعد مهم:
- لاگ فقط روی **stderr**؛ stdout فقط frameهای پروتکل.
- `header_len <= 64KB` و `payload_len <= 8MB`.
- فیلدهای ناشناخته را نادیده بگیرید.
- `hello.id` و `hello.version` باید با manifest برابر باشند.
- اگر از `engine-sdk` استفاده می‌کنید، `run()` پیش از شروع حلقه پروتکل CPU را بررسی می‌کند: روی x86_64 بدون AVX2 پیام خوانا روی stderr چاپ و با کد 78 خارج می‌شود (نه crash). با `AVAKIT_ALLOW_NO_AVX2=1` این بررسی دور زده می‌شود.

## ۳. اجرای conformance

ابزار `tools/engine-conformance` (کارت ۶) هر هسته را با spawn واقعی تست می‌کند:

```
engine-conformance --manifest path/to/my-engine/engine.json
```

تست‌های اجباری (جزئیات در `docs/protocol.md` §۱۴):
1. **load**: هسته `hello` را با `protocol=1`, `id`, `version` درست می‌فرستد و پس از `load`، `ready` می‌دهد.
2. **job**: `start` → input → `end` → `done` بدون خطا؛ خروجی ساختاری معتبر است.
3. **cancel**: `start` → چند ورودی → `cancel` → دقیقاً یک `cancelled` در کمتر از ۵ ثانیه، و job بعدی پس از آن درست کار می‌کند. اگر job پیش از رسیدن `cancel` تمام شده باشد، `done` یا `error` قبلی همان پایانی معتبر است.
4. **cancel برای job تمام‌شده یا ناشناخته**: `cancel` برای job پایانی‌شده و برای `job_id` ناموجود → هسته هیچ پیام پروتکلی برنمی‌گرداند (فقط stderr) و job بعدی درست کار می‌کند.
5. **ورودی خراب**: frame با JSON نامعتبر یا type ناشناخته یا payload بیش از سقف → `error` با کد مناسب، پروسه کرش نمی‌کند (یا اگر fatal است، پیام درست می‌دهد).
6. **shutdown**: `shutdown` → خروج با کد ۰ در کمتر از ۳ ثانیه.
7. **نتیجه بزرگ‌تر از 64KB**: JSON نتیجه بیش از 65,536 بایت باشد (مثلاً OCR چندصد خط) و کامل در payload برسد؛ header کوچک بماند؛ host متن/lines را بیت‌به‌بیت بازسازی کند.
8. **نتیجه بزرگ‌تر از 8MB**: تقسیم به چند `result` با `chunk` پیوسته و `final: true` در آخرین قطعه؛ هر payload ≤ 8,388,608 بایت؛ host متن و آرایه‌ها را به ترتیب کامل بازسازی کند.
9. **cancel حین streaming**: `cancel` در میانه ارسال `audio_in` و دریافت `partial`/`audio_out` → دقیقاً یک `cancelled` در کمتر از ۵ ثانیه، هیچ پیام دیگری برای همان job، و job بعدی بدون restart درست کار کند.
10. **ارسال و دریافت هم‌زمان حجم زیاد**: host پیوسته `audio_in` می‌فرستد در حالی که هسته `audio_out`/`partial`/`progress` تولید می‌کند → بدون deadlock یا از دست رفتن frame، کل bytes ها درست منتقل شوند.

`engines/echo` باید همه این تست‌ها را پاس کند و به‌عنوان مثال مرجع استفاده شود.

## ۴. نصب در برنامه

1. پوشه هسته را در `~/.local/share/avakit/engines/<id>/` (یا `$XDG_DATA_HOME/avakit/engines/<id>/`) کپی کنید.
2. در UI، فهرست هسته‌ها را باز کنید (Registry هنگام start یا با «Scan» پوشه را می‌خواند). هسته بدون rebuild برنامه ظاهر می‌شود.
3. مدل‌ها را از طریق `/models` نصب یا تعریف کنید: لینک هاگینگ‌فیس، فایل ZIP، فایل مدل محلی (GGUF) یا مدل API (در صورت داشتن `api_model` در manifest) در کارت «افزودن مدل» (مدل سفارشی برای هر هسته، بدون نیاز به manifest)، یا دکمه دانلود مدل‌های manifest (URL/sha256/size)، یا import از مسیر محلی/آپلود فایل. اگر manifest `url` ندارد، فایل‌ها را داخل پوشه هسته قرار دهید.
4. در صفحه بخش مربوطه، هسته و مدل را انتخاب و execute کنید.

## ۵. چک‌لیست افزودن هسته دوم STT (مثال مشخص: `tinyasr-2`)

اگر یک هسته STT دوم با id `tinyasr-2` بخواهیم، دقیقاً این‌ها لازم است:
- **ایجاد شود (جدید):**
  - `engines/tinyasr-2/engine.json` — manifest با `id: "tinyasr-2"`, `kind: "stt"`, `accepts: [{"type":"audio","rate":16000,"channels":1}]`, `models: [...]`, `params: {...}`، `exec: "engine-tinyasr-2"`.
  - `engines/tinyasr-2/Cargo.toml` و `engines/tinyasr-2/src/main.rs` (و در صورت نیاز `vendor/tinyasr` کپی‌شده).
  - مدل‌های آن در manifest با URL/sha256/size (بدون ذخیره در git).
- **تغییر نکند (هیچ):** هیچ فایلی در `python/avakit/**` (presentation/application/domain/infrastructure پایتون)، هیچ فایلی در `apps/web/src/**` (UI در ریپوی avakit)، `crates/engine-protocol`, `crates/engine-sdk` (مگر باگ در خود SDK که bugfix جداگانه و مستند شده باشد).
- **ممکن است تغییر کند (فقط داده/config در صورت نیاز):** `tools/engine-conformance` اگر هسته نوع جدیدی از تست لازم داشته باشد؛ `docs/deps.lock.md` برای ثبت نسخه جدید.

یعنی افزودن هسته STT دوم = کپی پوشه + manifest + باینری؛ host و UI خودشان هسته را از Registry می‌خوانند و در انتخابگر هسته صفحه `/stt` نمایش می‌دهند.
