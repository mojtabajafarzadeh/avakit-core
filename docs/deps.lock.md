# وابستگی‌ها، نسخه‌ها، commitها و هش‌ها

تاریخ بررسی: 2026-12-25. همه URLها به commit pin شده‌اند (نه `main`).

> این فایل در ریپوی `avakit-core` قرار دارد و وابستگی‌های هسته و host را ثبت می‌کند. بخش frontend
> (بخش ۴) مربوط به UI در ریپوی `avakit` است و فقط برای مرجع اینجا مانده است.

## ۱. ریپوهای مرجع (سورس)

| جزء | مخزن | commit/branch | لایسنس |
|---|---|---|---|
| VoxaLocal | https://github.com/amirrezamortazavifard/VoxaLocal | `main` = `8d642644def2aa88ed47908db3bb71163f25b207` (2026-12-14) | GPL-3.0-or-later (فایل LICENSE متن GPLv3؛ GitHub API: GPL-3.0) |
| tinyasr (upstream پایه vendor) | https://github.com/dkaraush/tinyasr | commit `42d8e11e13653f73c99978521de1c5dd145d0332` (2026-11-22) — نسخه vendorشده در VoxaLocal با پچ‌های محلی (اینجا 003) | GPL-3.0-or-later |
| pokka | https://github.com/bgub/pokka | `main` = `13eb32dabc2c258e466e2f7f9c36a4fe9d13f4f0` (2026-12-23) | Apache-2.0 (`rust/pokka-core/Cargo.toml`)، Mimi: CC-BY-4.0 |
| fast-dpdfnet | https://github.com/suyash-singh101/fast-dpdfnet | `main` = `87b4d587038bf1c64cc5473da5c1af39cd970329` (2026-12-10) | Apache-2.0 |
| DPDFNet (Ceva) | https://github.com/ceva-ip/DPDFNet | `main` = `9bd9844a227bb6aa57e55588d8d0e961fcff1c46` (2026-09-09) | Apache-2.0 |
| pdfium-binaries | https://github.com/bblanchon/pdfium-binaries | `master` = `1534a5845fe94615e981afcc3eb3bc1663c89c80` (2026-12-23)؛ release `chromium/8230` | MIT (wrapper)؛ PDFium و کتابخانه‌های همراه در پوشه `licenses/` |
| Bina-0.4-Microscopy-Rust (ریپوی هسته OCR) | https://huggingface.co/Reza2kn/Bina-0.4-Microscopy-Rust | `main` = `126d4cc09035b60b204cdb08fa1e68588fa36b8e` (2026-11-30) | CC BY-NC 4.0 |
| llama.cpp | https://github.com/ggml-org/llama.cpp | سورس همراه crate `llama-cpp-sys-2` نسخه 0.1.161 (از `utilityai/llama-cpp-rs` commit `e7af607ebd5ec2932709ef918c17cca2f9b0fce4`) | MIT |
| llama-cpp-rs (`llama-cpp-2`) | https://github.com/utilityai/llama-cpp-rs | commit `e7af607ebd5ec2932709ef918c17cca2f9b0fce4` (crate `=0.1.161`) | MIT OR Apache-2.0 |
| tinytranslate | https://github.com/dkaraush/tinytranslate | commit `7a5531ca12c0712394664dd7dc9f94d888c9a6c5` (crate 0.2.0) | Apache-2.0 |

## ۲. مدل‌ها و فایل‌های باینری

### STT (tinyasr / VoxaLocal commit `8d642644`)

| فایل | حجم (بایت) | SHA-256 | URL (commit-pinned) |
|---|---:|---|---|
| `en-fa.tzf.gz` | 30,111,631 | `026ec5da9f9eede7619f2c18e1fe2766a389dd6368f998572d2edc7cb9e36411` | https://raw.githubusercontent.com/amirrezamortazavifard/VoxaLocal/8d642644def2aa88ed47908db3bb71163f25b207/models/en-fa.tzf.gz |
| `en-fa.tzf` (پس از gunzip) | 34,619,127 | `35464d05b0f542c898a1194fb7d5abcb99f2743760abcf4dc48934e08a0583c8` | — (باز شده از بالا؛ magic `TZF3`) |
| `silero_vad.onnx.gz` (سازگار با tinyasr — در `src-tauri/models/`) | 1,945,092 | `cf8770c9376f65ffb8c6667bbca0edb993d9768902b3a0200b1041bcb16adaa4` | https://raw.githubusercontent.com/amirrezamortazavifard/VoxaLocal/8d642644def2aa88ed47908db3bb71163f25b207/src-tauri/models/silero_vad.onnx.gz (همان فایل در `https://raw.githubusercontent.com/dkaraush/tinyasr/42d8e11e13653f73c99978521de1c5dd145d0332/models/silero_vad.onnx.gz` و در `~/VoxaLocal` commit `e7a7268b`) |
| `silero_vad.onnx` (پس از gunzip، سازگار با tinyasr) | 2,327,524 | `1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3` | — |
| `silero_vad.onnx.gz` نسخه `models/` VoxaLocal (**سازگار نیست** با tinyasr) | 1,936,861 | `4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13` | https://raw.githubusercontent.com/amirrezamortazavifard/VoxaLocal/8d642644def2aa88ed47908db3bb71163f25b207/models/silero_vad.onnx.gz |
| `silero_vad.onnx` از gz بالا (**سازگار نیست** — خروجی spox با نام تنسورهای `16k/...`؛ tinyasr در `vad.rs` نام‌های `If_0_then_branch__Inline_0__...` را می‌جوید و خطای `silero_vad.onnx: weights not found (Silero VAD v5 expected)` می‌دهد) | 2,204,103 | `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31` | — |
| `shenava-rizeh-v1.6.tzf` | 34,619,127 | `df181fd7664592c013d0b8346f41331be16c50ddc7ddea8c38bbc3abe9965fc1` | https://huggingface.co/Reza2kn/Shenava-Rizeh-v1.6/resolve/ba40e475ebb59484ef5ffbfdd7cb030848525e34/shenava-rizeh-v1.6.tzf (sha HF: `ba40e475ebb59484ef5ffbfdd7cb030848525e34`) — یا https://raw.githubusercontent.com/amirrezamortazavifard/VoxaLocal/8d642644def2aa88ed47908db3bb71163f25b207/models/shenava-rizeh-v1.6.tzf |
| `silero_vad.onnx` نسخه HF Shenava (**سازگار نیست** با tinyasr؛ همان `f6f4407b...`) | 2,204,103 | `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31` | https://huggingface.co/Reza2kn/Shenava-Rizeh-v1.6/resolve/ba40e475ebb59484ef5ffbfdd7cb030848525e34/silero_vad.onnx |

نکته: حجم `en-fa.tzf` بازشده دقیقاً همان 34,619,127 بایت PLAN است.
نکته VAD (تأییدشده در کارت ۱، `docs/spikes.md`): فقط `src-tauri/models/silero_vad.onnx.gz` (`cf8770c9...` → `1a153a22...`) با tinyasr vendored کار می‌کند؛ فایل `models/silero_vad.onnx.gz` و فایل HF Shenava با ساختار تنسور متفاوت خطا می‌دهند. URL فایل `models/en-fa.tzf.gz` همچنان همان `026ec5da...` است.
 hash فایل gz با git blob در `dkaraush/tinyasr` (`7e05ada18689b74815f301c02157c898bbd855a5`) یکی است.

### TTS (pokka HF `bgub/pokka`, revision `b446ce463298e0b45565b8885c6ab5d74b5e141e`)

پیش‌فرض: `pokka-mini-q8`. مسیر URL: `https://huggingface.co/bgub/pokka/resolve/b446ce463298e0b45565b8885c6ab5d74b5e141e/<path>`

| فایل | حجم (بایت) | SHA-256 (LFS) |
|---|---:|---|
| `pokka-mini-q8/model.safetensors` | 151,480,484 | `a3f068aac433298ef35342c3772db2a533eccaa56708a12475f5cb92eabb4b38` |
| `pokka-mini-q8/config.json` | 1,687 | `922dfef2404444a5af40c72bc019363ff2ef17d15fca06c633aff15bd985d3f5` (هش کل فایل محاسبه شد) |
| `pokka-mini-q8/tokenizer-v5.json` | 961,201 | `631b948cc618319785a833f1d210b2d4c4278e7a2690cc0d559578e771036b46` |
| `pokka-mini-q8/frontend-pin.json` | 22,034 | `a3079a793bba5eaf3c02d3e2b0283503d0d7a0dc83861bd37286e7e7d1cd40b1` |
| `pokka-mini-q8/assets/en_gb.json.gz` | 1,425,942 | `d428710d59953a0025471750112ba8c60f2e9c355d6127cc3341d49097242a55` |
| `pokka-mini-q8/assets/en_pos.bin.gz` | 1,289,314 | `27a7d8252ec54e0d1606bc749c2bb6ca30bd135a6b5ca90b1f0f3fdc8dd636e0` |
| `pokka-mini-q8/assets/en_us.json.gz` | 1,347,651 | `321b89f9cb51f374bee52c06d29a12af8bace6319266568d37c61185163f99b0` |
| `pokka-mini-q8/assets/fr_ipa.json.gz` | 1,087,353 | `48d90776a0cbcf27e947a4a48f24c73117ae3a2aba37d53ea1568740a9e3dae9` |
| `pokka-mini-q8/assets/ru_stress.json.gz` | 2,319,790 | `c90d5eb5144d828b1ba92b423ead39d18c765eef3060e3345f5afb5688539901` |
| `pokka-mini-q8/assets/zh_phrases.json.gz` | 1,803,247 | `b96fcd897a3e9c58260b51afbac017f6c9994fb1e1851205fc45f6a199a97837` |
| `pokka-mini-q8/voices/presets/fa.safetensors` | 8,568 | `a833a0831d6aead58444c5a7dd1129a2ea5dec3543ac988719a14bff5df32ee4` |
| `pokka-mini-q8/voices/voices.json` | 19,620 | `59790571d77d2a0755769f8ffa9c86dd56fbc0e2f5da89b153944ced31081058` |
| (کل `pokka-mini-q8/`: ۳۰ صوت preset + assets + model) | ~162 MB | — |
| `pokka-q8/model.safetensors` | 486,576,568 | `ab8ede4792d1efb9ac0d91825737ed9ae44c7ffdb93ef98463a57afc1f11b514` |
| `pokka-q8/config.json` | 1,683 | `fdae4ba6ff648fcf19ab3fa12643a368f14ce7aa0cdfb2a7eecb14850301c23f` |
| `pokka-q8/tokenizer-v5.json` | 961,201 | `631b948cc618319785a833f1d210b2d4c4278e7a2690cc0d559578e771036b46` |
| `pokka-q8/frontend-pin.json` | 22,034 | `a3079a793bba5eaf3c02d3e2b0283503d0d7a0dc83861bd37286e7e7d1cd40b1` |
| `pokka-q8/voices/presets/fa.safetensors` | 8,568 | `a833a0831d6aead58444c5a7dd1129a2ea5dec3543ac988719a14bff5df32ee4` |
| `pokka-q8/voices/voices.json` | 25,971 | `615dabde306764eafbd84afba8a6a74f51e4f7ad661e0b83fb7453d7155beb7d` (`default_by_lang.fa = "fa"`) |

SHA-256 کامل همه فایل‌های pokka-q8/pokka-mini-q8 از طریق Hugging Face tree API در دسترس است؛ فقط فایل‌های اصلی در این جدول آمده. `voices/voices.json` نسخه `pokka-1.0-studio-cast`، ۴۰ صوت (۳۰ برای mini)، صوت فارسی: «Persian — Female (Mana-TTS)» لایسنس CC0-1.0.

مدل `pokka-q8` در `engines/pokka/engine.json` با هر ۵۴ فایل پوشه `pokka-q8` در commit `b446ce463298e0b45565b8885c6ab5d74b5e141e` ثبت شده است (مدل `model.safetensors` ۴۸۶٬۵۷۶٬۵۶۸ بایت + `assets/*.gz` + همه ۴۰ فایل `voices/presets/*.safetensors` + فایل‌های کوچک؛ فایل‌های غیر-LFS کوچک با `git_sha1` از HF tree API تأیید می‌شوند).

### Denoise (DPDFNet)

| فایل | حجم (بایت) | SHA-256 | URL |
|---|---:|---|---|
| `onnx/baseline.onnx` (Ceva-IP HF) | 8,722,707 | `371d26182aff0e1e0d31354e24c81f79cd57458f5a7dd003fc10a7ebf64255e0` | https://huggingface.co/Ceva-IP/DPDFNet/resolve/dd6818d00f50c836fed43a6243ebe49116de5964/onnx/baseline.onnx (sha HF: `dd6818d00f50c836fed43a6243ebe49116de5964`) |
| `dpdfnet_baseline.onnx` (sherpa-onnx release) | 8,791,035 | `debaf0e8893479fca91b8b4c1eae8db195aa8980ccc9012f5809fde2b738151a` | https://github.com/k2-fsa/sherpa-onnx/releases/download/speech-enhancement-models/dpdfnet_baseline.onnx |
| خروجی `fast-dpdfnet optimize --mode t1 --model baseline`: `baseline_t1_fp32.onnx` و `baseline_t1_qint8.onnx` | بعد از ساخت (README: ~۸٫۳MB و ~۲٫۸MB) | بعد از اجرای کارت ۲ ثبت شود | تولید محلی |

- `dpdfnet_baseline.onnx` sherpa-onnx metadata: `model_type=dpdfnet`, `version=1`, `profile=dpdfnet_16khz`, `sample_rate=16000`, `n_fft=320`, `hop_length=160`, `window_length=320`, `window_type=vorbis`, `normalized=0`, `center=1`, `pad_mode=reflect`, `freq_bins=161`, `erb_bins=32`, `spec_bins=96`, `state_size=38256`, `erb_norm_state_size=32`, `spec_norm_state_size=96`.
- `checksum.txt` در همان release فقط برای gtcrn_simple، inp_16k.wav و speech_with_noise.wav است؛ sha256 `dpdfnet_baseline.onnx` بالا از دانلود مستقیم محاسبه شده. (این دانلود در مرحله ۰/۱ فقط برای بررسی و با اجازه شما انجام شد.)

### OCR (Bina HF `Reza2kn/Bina-0.4-Microscopy-Rust`, revision `126d4cc09035b60b204cdb08fa1e68588fa36b8e`)

URL پایه: `https://huggingface.co/Reza2kn/Bina-0.4-Microscopy-Rust/resolve/126d4cc09035b60b204cdb08fa1e68588fa36b8e/`

| فایل | حجم (بایت) | SHA-256 |
|---|---:|---|
| `models/reader.onnx` | 32,591,463 | `59033bc388a3b02387dc23593b62bc8af0eef0e5076d309ae2ffb53381e3a512` |
| `models/reader.int8.onnx` | 8,912,732 | `6f63a4f371541961c46afe32a7887ff73d173458187eca2971bfd80a06c308e2` |
| `models/det_main.onnx` | 2,850,005 | `7e7c165543674861b21d38fe69705ad4ca651cdc068cf28ca1fbf8a93cade48b` |
| `models/det_print.onnx` | 2,849,985 | `1dc6aea3a33db941c0cb991d9820dc81cdbd3e8807aa9ef5a4b9b60d207bd8ff` |
| `models/vocab.json` | 20,007 | `d4330d46b65dca6f328fa6191bf02240c819ad83d9216bd9c78c13de895048dc` |
| `models/vocab_bidi.json` | 32,861 | `a19b9213e7f2831a865182b6c18c9b44522882dc5ad9ba29ba4989c92b6ce8bb` |
| `src/main.rs` | 30,824 | — |
| `Cargo.toml` | 983 | — |
| `bin/bina-microscopy-linux-x86_64` | 31,908,016 | `96816a256eb330aa193e57afd8170e53d0b8b027d9cabc313edfe6d9b7c6a222` (باینری آماده لینوکس، مرجع) |
| `examples/demo.png` | 41,660 | — |

### Summarize (Qwen2.5-1.5B-Instruct GGUF، مدل پیش‌فرض هسته `llama`)

مدل‌ها در git نیستند و فقط با کلیک کاربر در صفحه `/models` دانلود می‌شوند. لایسنس Apache-2.0 (`commercial_use: true`).

| فایل | حجم (بایت) | SHA-256 | URL (commit-pinned) |
|---|---:|---|---|
| `qwen2.5-1.5b-instruct-q4_k_m.gguf` | 1,117,320,736 | `6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e` | https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf |

هسته `llm-api` مدلی از manifest ندارد و به سرور OpenAI-compatible انتخاب کاربر (محلی مثل Ollama/llama.cpp server یا API ابری) وصل می‌شود. مدل‌های API (endpoint، نام مدل و کلید) از تب «از API» صفحه `/models` به‌عنوان مدل سفارشی همان هسته تعریف و در `installed_models.config_json` ذخیره می‌شوند؛ `base_url`، `model_name` و `api_key` همچنان در تنظیمات هر هسته هم قابل ذخیره به‌عنوان پیش‌فرض هستند.

### Translate (TinyTranslate commit `7a5531ca12c0712394664dd7dc9f94d888c9a6c5`)

مدل‌ها در git نیستند و فقط با کلیک کاربر در صفحه `/models` دانلود می‌شوند. فایل‌های منبع gzip از `https://raw.githubusercontent.com/dkaraush/tinytranslate/7a5531ca12c0712394664dd7dc9f94d888c9a6c5/models/<name>.ttpack.gz` گرفته می‌شوند و در manifest با `git_sha1` (git blob sha1 فایل gzip)، `size` (حجم gzip) و `uncompressed_size` (حجم `.ttpack` بازشده از gzip trailer) ثبت شده‌اند؛ فایل‌های مقصد `.ttpack` باز می‌شوند.

- مدل پیش‌فرض `fa-de-en`: `core.ttpack` (منبع `core.ttpack.gz`، ۲۵٬۴۱۷٬۲۹۷ بایت) + سه فایل هر یک از زبان‌های `fa`، `de`، `en` (۱۰ فایل).
- ۷۹ زبان دیگر (پس از `fa`، `de`، `en`) به‌عنوان addon با سه فایل `<lang>.ttpack`، `<lang>_in.ttpack` و `<lang>_out.ttpack` در manifest هستند؛ فهرست کامل و حجم‌ها در `engines/tinytranslate/engine.json` است.
- کد crate: `tinytranslate` 0.2.0، Apache-2.0؛ مدل‌ها و خود کتابخانه طبق README بالا Apache-2.0 هستند.
- تست اختیاری با مدل واقعی وقتی `AVAKIT_TEST_TINYTRANSLATE_DIR` تنظیم باشد (بدون دانلود خودکار در تست‌ها).

### PDFium (`bblanchon/pdfium-binaries` release `chromium/8230`، بدون V8)

در نسخه ۱ (وب‌اپ محلی لینوکس) رندر PDF در host پایتون با `pypdfium2` انجام می‌شود. `pypdfium2` 5.16.0 (BSD-3-Clause/Apache-2.0، https://pypi.org/project/pypdfium2/) PDFium را داخل wheel خود دارد؛ wheel لینوکس: `pypdfium2-5.16.0-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (4,119,012 بایت، sha256 `0e3db86fab2a61f32fee081bad893fd7935bf2ff48f1dadd4d38d53d27058e75`). در این محیط نصب نیست (`pip install pypdfium2`).

برای مرجعِ باینری PDFium (منبعی که pypdfium2 از آن استفاده می‌کند) در `bblanchon/pdfium-binaries` release `chromium/8230`:

| فایل | حجم (بایت) | SHA-256 | URL |
|---|---:|---|---|
| `pdfium-linux-x64.tgz` | 4,045,160 | `c6574db9540041abed514ec5ab51a764a281b9c36bee764b81397ac39ead63a8` | https://github.com/bblanchon/pdfium-binaries/releases/download/chromium/8230/pdfium-linux-x64.tgz |
| `pdfium-v8-linux-x64.tgz` (استفاده نمی‌شود) | 14,625,678 | `aefb0f5bc64d1f81143279211d89f3409914ca4bc2178fd934abfc5693d39b29` | .../pdfium-v8-linux-x64.tgz |

(بسته‌های قبلی ویندوز `pdfium-win-x64.tgz` 4,169,186 بایت sha256 `87e9e231c61305fb571cd18e2fa19f9d95a2f3604bd2214a82153da9bfaebdfa` و `pdfium-v8-win-x64.tgz` 13,562,083 بایت sha256 `f84314f2dfd8bd25bdf7a1ce52a58728baf392526088b214a285adee386a19a0` برای ویندوز بودند و در نسخه ۱ استفاده نمی‌شوند.)

پوشه `licenses/` این بسته‌ها (مثلاً `lcms.txt`, `abseil.txt`, `dragonbox-Boost.txt`, `simdutf.txt` و غیره) باید در notices برنامه و `LICENSE_NOTICES.md` بیاید.

## ۳. کتابخانه‌های Rust (نسخه‌های نقل‌شده از VoxaLocal `Cargo.lock` و crates.io)

| crate | نسخه | لایسنس | مخزن |
|---|---|---|---|
| `tinyasr` | 0.1.0 (vendor VoxaLocal commit `8d642644`، بر پایه `42d8e11`) | GPL-3.0-or-later | https://github.com/dkaraush/tinyasr |
| `pokka-core` | 1.0.5 (git commit `13eb32da...`) | Apache-2.0 | https://github.com/bgub/pokka |
| `sherpa-onnx` | 2.0.4 (VoxaLocal: 2.0.3) | Apache-2.0 | https://github.com/k2-fsa/sherpa-onnx |
| `sherpa-onnx-sys` | 2.0.4 (لینوکس: `https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.4/sherpa-onnx-v2.0.4-linux-x64-static-lib.tar.bz2`، 25,417,761 بایت، sha256 `26b2dcc7d07885bf3d0662c656bd6f8bdd24f83dad024fead68b1571aba052ed`) | Apache-2.0 | https://github.com/k2-fsa/sherpa-onnx |
| `ort` | `=2.0.0-rc.15` | Apache-2.0 یا MIT (بررسی در کارت ۱۶) | https://github.com/pykeio/ort |
| `llama-cpp-2` / `llama-cpp-sys-2` | `=0.1.161` (پین‌شده در `engines/llama/Cargo.toml`) | MIT OR Apache-2.0 | https://github.com/utilityai/llama-cpp-rs |
| `tinytranslate` | 0.2.0 (git commit `7a5531ca12c0712394664dd7dc9f94d888c9a6c5`) | Apache-2.0 | https://github.com/dkaraush/tinytranslate |
| `ureq` | 3.x (با feature `rustls`) | MIT OR Apache-2.0 | https://github.com/algesten/ureq |
| `summarize-common` | محلی (`crates/summarize-common`) | GPL-3.0-or-later | همین ریپو (chunking و map-reduce برای هسته‌های summarize) |
| ~~`rubato`~~ | حذف شد (به جای آن ffmpeg در host پایتون) | — | — |
| ~~`cpal`~~ | حذف شد (ضبط میکروفون فقط در مرورگر) | — | — |
| ~~`symphonia`~~ / ~~`opus`~~ | حذف شدند (decode با ffmpeg در host) | — | — |
| ~~`rusqlite`~~ | در host پایتون جای آن `sqlite3` (stdlib) است | — | — |
| ~~`pdfium-render`~~ | حذف شد (رندر PDF با `pypdfium2` در host پایتون) | — | — |
| ~~`tauri`~~ / ~~`tauri-plugin-global-shortcut`~~ | حذف شدند (نسخه ۱ وب‌اپ محلی است) | — | — |
| `flate2` | 1.1.11 | MIT OR Apache-2.0 | https://github.com/rust-lang/flate2-rs |
| `serde_json` | 1.0.154 | MIT OR Apache-2.0 | https://github.com/serde-rs/json |
| `crossbeam-channel` | 0.5.17 | MIT OR Apache-2.0 | https://github.com/crossbeam-rs/crossbeam |
| `parking_lot` | 0.12.5 | MIT OR Apache-2.0 | https://github.com/Amanieu/parking_lot |
| `chrono` | 0.4.45 | MIT OR Apache-2.0 | https://github.com/chronotope/chrono |
| `uuid` | 1.29.3 | Apache-2.0 OR MIT | https://github.com/uuid-rs/uuid |
| `log` | 0.4.35 | MIT OR Apache-2.0 | https://github.com/rust-lang/log |
| `env_logger` | 0.11.12 | MIT OR Apache-2.0 | https://github.com/rust-lang/log |

## ۴. frontend (`apps/web/package.json`)

نسخه‌ها از `apps/web/package.json` فعلی (React + TypeScript + Tailwind، Vite). `package-lock.json` هنوز در مخزن نیست (اولین `npm install` آن را می‌سازد)؛ تا آن زمان نصب npm قابل تکرار تضمین‌شده نیست.

| بسته | نسخه | لایسنس |
|---|---|---|
| `react` / `react-dom` | ^19.3.1 | MIT |
| `tailwindcss` / `@tailwindcss/vite` | ^4.3.3 | MIT |
| `vite` | ^8.3.8 | MIT |
| `@vitejs/plugin-react` | ^6.3.0 | MIT |
| `typescript` | ~5.9.3 | Apache-2.0 |
| `@types/react` / `@types/react-dom` | ^19.3.0 | MIT |
| `eslint` / `@eslint/js` | ^9.39.4 | MIT |
| `typescript-eslint` | ^8.76.0 | MIT |
| `eslint-plugin-react-hooks` | ^7.1.1 | MIT |
| `globals` | ^14.0.0 | MIT |
| Vazirmatn (فونت‌ها در `apps/web/src/assets/fonts`) | — | OFL-1.1 (`OFL.txt`) |
| ~~`@tauri-apps/api`~~ | حذف شد (ارتباط با FastAPI REST/WebSocket) | — |
| ~~`lucide-react`~~ | حذف شد (استفاده نمی‌شود) | — |

## ۵. محیط اجرا و build (تأییدشده 2026-12-25 روی Ubuntu 24.04.4 LTS / WSL2)

### ابزارهای نصب‌شده
| ابزار | نسخه | مسیر |
|---|---|---|
| cargo / rustc / rustup | cargo 1.99.1 (5f94df478 2026-08-27)، rustc 1.99.1 (58cf8f9c3 2026-10-13)، rustup 1.29.2 | `/home/amiram/.cargo/bin/` — toolchain `stable-x86_64-unknown-linux-gnu` (clippy 0.1.99، rustfmt 1.10.0)؛ host `x86_64-unknown-linux-gnu` |
| node | v24.19.0 | `/usr/local/bin/node` (`/usr/bin/node` هم v18.19.1 است؛ PATH اول `/usr/local/bin` را می‌بیند) |
| npm / npx | 11.17.0 | `/usr/local/bin/npm` — registry: `https://npm.chrepo.ir/` (تست `npm view react version` → `19.3.1`) |
| gcc / g++ / cc | 13.3.0 (Ubuntu 13.3.0-6ubuntu2~24.04.2) | `/usr/bin/` |
| clang | 21.0.0 | `/home/amiram/.local/share/swiftly/bin/clang` |
| pkg-config | 1.8.1 | `/usr/bin/pkg-config` |
| python3 / pip | Python 3.12.3 / pip 24.0 | `/usr/bin/python3`، `/usr/bin/pip` — دستور `python` وجود ندارد |
| make / cmake | GNU Make 4.3 / cmake 3.28.3 | `/usr/bin/` |
| ffmpeg / ffprobe | 6.1.1-3ubuntu5 | `/usr/bin/` |
| sqlite3 | 3.45.1 | `/usr/bin/sqlite3` |
| git / curl / gh | 2.43.0 / 8.5.0 / 2.106.1 | `/usr/bin/` |
| pdfium-render / pypdfium2 | نصب نیست (`pip install pypdfium2` در کارت ۹) | — |
| `libasound2-dev` | نصب نیست و **لازم نیست** (ضبط صدا در مرورگر است) | — |

### بسته‌های پایتون نصب‌شده
`fastapi 0.138.1`, `uvicorn 0.49.0`, `websockets 16.0`, `starlette 1.3.1`, `pydantic 2.13.4`, `pydantic-settings 2.14.2`, `python-multipart 0.0.32`, `aiofiles 25.1.0`, `Jinja2 3.1.6`, `httpx 0.28.1`, `pytest 9.1.1`, `pytest-asyncio 1.4.0`, `pytest-cov 7.1.0`, `numpy 2.5.3`, `scipy 1.18.1`, `soundfile 0.14.0`, `Pillow 12.1.1`, `av 18.1.0`, `onnxruntime 1.29.0`, `huggingface_hub 1.28.0`, `websocket-client 1.7.0`.
**نصب نیست:** `pypdfium2`, `onnx`, `torch`, `onnxscript`, `sounddevice`, `aiosqlite`.

### دانلودهای زمان build (همه از سورس نسخه pin‌شده)
جزئیات و دستورهای دادن فایل محلی در `docs/architecture.md` §۱۴ آمده است:
- `sherpa-onnx-sys 2.0.4`: `https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.4/sherpa-onnx-v2.0.4-linux-x64-static-lib.tar.bz2` (25,417,761 بایت، sha256 `26b2dcc7d07885bf3d0662c656bd6f8bdd24f83dad024fead68b1571aba052ed`) → با `SHERPA_ONNX_ARCHIVE_DIR` یا `SHERPA_ONNX_LIB_DIR` عرضه شود.
- `ort-sys 2.0.0-rc.15`: `https://cdn.pyke.io/0/pyke:ort-rs/ms@1.31.0/x86_64-unknown-linux-gnu.tar.lzma2` (10,744,417 بایت، sha256 `02aac0d3b4927026292088986d7a377c657c88761b1c068be217a67b35447678`) → با `ORT_LIB_PATH` حاوی `libonnxruntime.a` عرضه شود. محتوای آرشیو (از `pykeio/ort-artifacts` commit `a756c60595a74b4dc286b89bcdf81a76f43df8fd`: `src/build.ts:425-436` و `src/static-build/CMakeLists.txt:200-203`) یک tar.lzma2 است که محتوای `artifact/onnxruntime/lib/` را در ریشه بدون پوشه تو‌در‌تو بسته‌بندی کرده و فایل اصلی به نام `libonnxruntime.a` است (در `ort-sys/build/static_link/mod.rs:116-119` وجود `libonnxruntime.a` در پوشه `ORT_LIB_PATH` کافی است).
- `opusic-sys 0.7.7` (اگر `cpal`/`opus` استفاده نشود، لازم نیست): سورس `opus/` دارد و با `cmake` بیلد می‌شود (بدون دانلود شبکه).
- `pdfium-render 0.9.8`: بدون build script؛ در نسخه ۱ جای آن `pypdfium2` است.
- `tinyasr` vendor و `pokka-core`: بدون build script و بدون دانلود.
- `llama-cpp-sys-2 0.1.161`: سورس llama.cpp همراه crate است و با `cmake` کامپایل می‌شود (بدون دانلود شبکه)؛ نیازمند `cmake`، کامپایلر C++ و `clang`/`libclang-dev` (bindgen) است. اولین build چند دقیقه طول می‌کشد.
- `sherpa-onnx-sys` فشرده‌سازی آرشیو را با `bzip2` و `tar` انجام می‌دهد (build-dependencies crateها).

### دستور نصب کمبودها (اجرا نشده؛ sudo رمز می‌خواهد)
```
sudo apt-get update && sudo apt-get install -y ffmpeg
pip install pypdfium2
```
(در این محیط `ffmpeg` از قبل نصب است.)

## ۶. وابستگی‌های ساخت باینری انتشار (`0.0.2`)

برای انتشارهای نسخه‌دار (از جمله `v0.0.1` و `v0.0.2`)، باینری تک‌فایلی هر پلتفرم از `python/packaging/` ساخته می‌شود. همهٔ URLها و SHA-256ها در `python/packaging/release_deps.json` و `.github/workflows/release.yml` pin و هنگام ساخت بررسی می‌شوند.

### پلتفرم‌ها و assetها

| پلتفرم | runner | target Rust | asset |
|---|---|---|---|
| Linux x86_64 (glibc ≥ 2.39) | `ubuntu-24.04` | `x86_64-unknown-linux-gnu` | `avakit-core-0.0.2-linux-x86_64` |
| Windows x86_64 | `windows-2022` | `x86_64-pc-windows-msvc` | `avakit-core-0.0.2-windows-x86_64.exe` |
| macOS arm64 | `macos-15` | `aarch64-apple-darwin` | `avakit-core-0.0.2-macos-arm64` |

### ابزارها و بسته‌های Python زمان ساخت

- Rust stable از طریق `dtolnay/rust-toolchain@stable` (نیازمند ≥ 1.92؛ `Cargo.lock` با `--locked` استفاده می‌شود).
- Python `3.12` از طریق `actions/setup-python@v5`.
- Linux: `build-essential`، `cmake`، `clang`، `libclang-dev` (Ubuntu 24.04؛ آرشیو از پیش ساختهٔ ONNX Runtime 1.31 برای لینوکس به glibc جدیدتر از 2.35 نیاز دارد).
- Windows: Visual Studio 2022 Build Tools (runner)، `cmake`، `LLVM/libclang` در `C:\Program Files\LLVM\bin` (در صورت نبود با Chocolatey نصب می‌شود)؛ لینک `DirectML.lib` از Windows SDK برای provider موجود در آرشیو استاتیک ONNX Runtime (DLL آن جزو ویندوز است).
- macOS: Xcode command line tools و `cmake` (و در صورت نبود `libclang.dylib` در Xcode، `llvm` از Homebrew)؛ `MACOSX_DEPLOYMENT_TARGET=13.4` و لینک `libclang_rt.osx.a` برای نماد `___isPlatformVersionAtLeast` موردنیاز کتابخانهٔ استاتیک ONNX Runtime.
- پین‌های مستقیم Python در `python/packaging/release_requirements.txt`:
  `fastapi==0.138.1`، `uvicorn==0.49.0`، `websockets==16.0`، `pydantic==2.13.4`، `pydantic-settings==2.14.2`، `python-multipart==0.0.32`، `aiofiles==25.1.0`، `httpx==0.28.1`، `pypdfium2==5.16.0`، `Pillow==12.1.1`، `pyinstaller==6.22.3` (وابستگی‌های غیرمستقیم توسط pip با همان نسخه‌های سازگار نصب و در لاگ workflow ثبت می‌شوند).

### آرشیوهای native زمان ساخت (دانلود و بررسی SHA-256 با `fetch_deps.py`)

| وابستگی | پلتفرم | URL / فایل | SHA-256 |
|---|---|---|---|
| sherpa-onnx 2.0.4 static lib | Linux x64 | `https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.4/sherpa-onnx-v2.0.4-linux-x64-static-lib.tar.bz2` | `26b2dcc7d07885bf3d0662c656bd6f8bdd24f83dad024fead68b1571aba052ed` |
| sherpa-onnx 2.0.4 static lib | Windows x64 (MT-Release) | `https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.4/sherpa-onnx-v2.0.4-win-x64-static-MT-Release-lib.tar.bz2` | `e20324f24f74efd6977b7b17bd21f0304e019c49f57f03fc81b40302c29a2be3` |
| sherpa-onnx 2.0.4 static lib | macOS arm64 | `https://github.com/k2-fsa/sherpa-onnx/releases/download/v2.0.4/sherpa-onnx-v2.0.4-osx-arm64-static-lib.tar.bz2` | `9ad41dac6b0dec78a6750a494eb596c9eadce91e0f232bfe1b361b1ced7cd25e` |
| ort-sys 2.0.0-rc.15 (ONNX Runtime 1.31.0) | Linux x86_64 | `https://cdn.pyke.io/0/pyke:ort-rs/ms@1.31.0/x86_64-unknown-linux-gnu.tar.lzma2` | `02aac0d3b4927026292088986d7a377c657c88761b1c068be217a67b35447678` |
| ort-sys 2.0.0-rc.15 (ONNX Runtime 1.31.0) | Windows x86_64 (DirectML) | `https://cdn.pyke.io/0/pyke:ort-rs/ms@1.31.0/x86_64-pc-windows-msvc+directml.tar.lzma2` | `f99aaef23f12986abb05924c944d8433521263ad756b462df762a5a982c98405` |
| ort-sys 2.0.0-rc.15 (ONNX Runtime 1.31.0) | macOS arm64 (CoreML) | `https://cdn.pyke.io/0/pyke:ort-rs/ms@1.31.0/aarch64-apple-darwin+coreml.tar.lzma2` | `4033efca0e6c1606bd2ec3870d4cb19d0dba0ad0160dbfb616e66cae969ed68c` |
| imageio-ffmpeg 0.8.2 wheel (ffmpeg 9.0.2 BtbN GPL) | Linux x86_64 | `https://files.pythonhosted.org/packages/5d/14/3b70aad546d18016d41ab45f41046ea0ab857a9b353fdf12f3f07a7a6f15/imageio_ffmpeg-0.8.2-py3-none-manylinux_2_28_x86_64.whl` | `4749aa8d7c46c0c194373e97d0dba0b8cee66cd1c4fcea84a91ac37d46f79dc1` |
| imageio-ffmpeg 0.8.2 wheel (ffmpeg 9.0.2 Gyan GPL) | Windows x86_64 | `https://files.pythonhosted.org/packages/d9/07/73b19acba7237928a8199c5526d9370b842bf51db457c4cbe835d7d2b9cd/imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl` | `c5d528e1daa9c17c71d7a600c31e1a0983ca739a20dd014159b2b7431b0b1ea7` |
| imageio-ffmpeg 0.8.2 wheel (ffmpeg 9.0 osxexperts GPL) | macOS arm64 | `https://files.pythonhosted.org/packages/dc/4d/6dd3d55215c69761ffcdd5042ac761cc8b70f2777f363e0e7850336523d0/imageio_ffmpeg-0.8.2-py3-none-macosx_12_0_arm64.whl` | `113f7c0b6ea4bbc67005ddb0d8b63ed27a35b01c13c79ea9c459442f627aa4f3` |

توضیح: آرشیوهای sherpa-onnx ویندوز طبق `sherpa-onnx-sys/build.rs` نسخهٔ `win-x64-static-MT-Release-lib.tar.bz2` هستند. برای `ort-sys` در ویندوز فقط بیلد `+directml` و در مک arm64 بیلد `+coreml` در `dist.tsv` موجود است؛ فایل کتابخانه (`onnxruntime.lib` / `libonnxruntime.a`) پس از استخراج LZMA2 در `ORT_LIB_PATH` قرار می‌گیرد. باینری‌های ffmpeg این wheelها استاتیک و GPL هستند؛ لینک منبع و build آن‌ها در `python/packaging/FFMPEG_NOTICE.txt` و `LICENSE_NOTICES.md` ثبت شده است.
