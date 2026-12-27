# 007: ادغام pokka (TTS) به عنوان path dependency به pokka-core

## وضعیت
پذیرفته‌شده (مرحله ۱)

## گزینه‌ها
1. **path/git dependency مستقیم به `rust/pokka-core` با commit pin‌شده** (انتخاب‌شده — PLAN).
2. crate crates.io `pokka-core` — وجود ندارد (پاسخ API crates.io: «crate `pokka-core` does not exist»).
3. اجرای `pokka-cli` (باینری موجود) به عنوان پروسه جدا و ترجمه متن به token id در host.
4. استفاده از پکیج پایتونی `pokka-tts` (PyPI 1.0.5) — ناقض معماری Rust آفلاین.

## مزایا و معایب
- گزینه ۱: API مستقیم، streaming و voice cloning در دسترس، بدون shell، مطابق PLAN. عیب: pin به commit و نگهداری patch اگر upstream تغییر کرد.
- گزینه ۲: ممکن نیست (منتشر نشده).
- گزینه ۳: `pokka-cli` ورودی متن ندارد؛ فقط `tokens_comma_sep` می‌گیرد (`rust/pokka-cli/src/main.rs:33-37`) و آن هم بدون voice cloning از فایل صوتی است؛ host باید tokenizer و normalizer را دوباره پیاده کند که ناقض جداسازی است.
- گزینه ۴: نیازمند Python در runtime و خارج از PLAN.

## تصمیم
گزینه ۱:
- `pokka-core = { git = "https://github.com/bgub/pokka", rev = "13eb32dabc2c258e466e2f7f9c36a4fe9d13f4f0" }` (نسخه `1.0.5`، Apache-2.0). feature پیش‌فرض `parallel` (CPU SIMD) کافی است؛ `wgpu-gpu` اختیاری/آزمایشی است.
- API مورد استفاده:
  - `PokkaModel::from_dir(bundle_dir, quantize_flow_to_q8: bool) -> Result<PokkaModel, String>` — مسیر bundle شامل `config.json`، `model.safetensors`، `tokenizer-v5.json`، `frontend-pin.json`، `assets/`، `voices/`.
  - `PokkaFrontend::from_bundle_dir(dir)` و `encode(language: &str, text: &str, variety: Option<&str>) -> Vec<u32>`. (برای `fa`، `normalizer` داخلی فقط نیم‌فاصله را حفظ می‌کند؛ نرمال‌سازی گفتاری فارسی با `crates/fa-text` قبل از فراخوانی انجام شود.)
  - `model.resolve_voice("fa", None) -> Result<(usize, &[f32]), String>` (پیش‌فرض فارسی `fa` است: `default_by_lang.fa = "fa"`، صوت «Persian — Female (Mana-TTS)» CC0-1.0).
  - `model.stream_tokens(&token_ids, voice_latents, voice_frames, &GenParams { temp: 0.25, eos_threshold: -4.0, steps_after_eos: 2, min_steps_before_eos: 6, max_steps: 300, chunk_frames: 4, seed: 470 }, None, |pcm: &[f32]| ...) -> GenStats` — callback هر قطعه PCM f32 24kHz مونو را می‌دهد.
  - `model.stream_until(...)` برای توقف با برگرداندن `false` از callback (برای cancel).
  - `model.synthesize_tokens(...) -> (Vec<f32>, GenStats)` برای خروجی کامل.
- voice cloning: مسیر ورودی WAV در `rust/pokka-cli/src/main.rs` وجود ندارد؛ `pokka-cli` فقط token id می‌گیرد و `--voice` آن نام preset است. مسیر واقعی در پایتون است (`pokka/cli.py:146-148` → `pokka/inference/tts.py:124-162` → `rust/pokka-py/src/lib.rs:79` `encode_voice`): فایل (WAV/FLAC/MP3/OGG/…) خوانده، مونو به ۲۴۰۰۰Hz تبدیل (در مرجع با `soundfile`/`scipy.signal.resample_poly`)، حداکثر `(max_seconds+0.25)*sr` نمونه بریده (پیش‌فرض `max_seconds=5.0`) و به `MimiEncoder::encode(&samples) -> Vec<f32>` داده می‌شود (خروجی frames×32، هر frame ۸۰ms). در Rust:
  - فایل صوتی ورودی را host با `AudioIO` (ffmpeg) به f32 مونو ۲۴kHz تبدیل و به هسته می‌دهد (یا خود هسته `MimiEncoder` را روی همان بافر اجرا می‌کند).
  - `MimiEncoder::from_file(bundle_dir/model.safetensors)` و `encoder.encode(&samples_24k)` → بردار مسطح `frames*32`؛ `voice_frames = samples.len()/1920` تقریباً (README: ۵ ثانیه) — تابع `encode` هر ۸۰ms یک بردار ۳۲ بعدی می‌دهد.
  - UI تیک «اجازه صاحب صدا را دارم» را اجباری می‌کند.
- خروجی: PCM f32 LE mono با نرخ ۲۴۰۰۰ Hz (`config.json`: `vocos.config.sample_rate = 24000`, `defaults.sample_rate = 24000`).
- مدل‌ها: `pokka-mini-q8` پیش‌فرض (162MB؛ `model.safetensors` ۱۵۱٬۴۸۰٬۴۸۴ بایت sha256 `a3f068aac433298ef35342c3772db2a533eccaa56708a12475f5cb92eabb4b38`؛ ۳۰ صوت شامل `fa`) و `pokka-q8` (497MB؛ `model.safetensors` ۴۸۶٬۵۷۶٬۵۶۸ بایت sha256 `ab8ede4792d1efb9ac0d91825737ed9ae44c7ffdb93ef98463a57afc1f11b514`؛ ۴۰ صوت شامل `fa`).
- زیرساخت‌های اضافه pokka: `config.json`, `frontend-pin.json` (۲۲٬۰۳۴ بایت), `tokenizer-v5.json` (۹۶۱٬۲۰۱ بایت), `assets/*.json.gz`, `voices/presets/*.safetensors` و `voices/voices.json`. همه در پوشه bundle مدل ذخیره می‌شوند.
- حق امتیاز: pokka Apache-2.0؛ Mimi (Kyutai) CC-BY-4.0 (در notices ذکر می‌شود).
