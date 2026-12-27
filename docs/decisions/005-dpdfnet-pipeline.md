# 005: pipeline حذف نویز DPDFNet (fast-dpdfnet در build + sherpa-onnx در runtime)

## وضعیت
پذیرفته‌شده (مرحله ۱)؛ تأیید نهایی مدل با تست واقعی در کارت ۲

## گزینه‌ها
1. **بهینه‌سازی ONNX با fast-dpdfnet در build و اجرای آن با `sherpa-onnx` crate (OfflineSpeechDenoiser / OnlineSpeechDenoiser)** (انتخاب‌شده — PLAN).
2. اجرای مدل upstream Ceva-IP بدون بهینه‌سازی.
3. استفاده از runtime اختصاصی fast-dpdfnet (batched) در پایتون یا پورت آن.
4. پیاده‌سازی STFT دستی روی `ort`.

## مزایا و معایب
- گزینه ۱: مطابق PLAN؛ sherpa-onnx crate رسمی (۲٫۰٫۴، Apache-2.0) هم `OfflineSpeechDenoiser` و هم `OnlineSpeechDenoiser` را با DPDFNet دارد (`OnlineSpeechDenoiserImpl::Create` در `online-speech-denoiser-impl.cc` هم `OnlineSpeechDenoiserDpdfNetImpl` را پشتیبانی می‌کند)؛ مدل بهینه‌شده امضای tensor اصلی را دارد و metadata sherpa-onnx حفظ می‌شود؛ خروجی ~۲۲٪ CPU کمتر (FP32 drop-in) یا ~۳۷٪ کمتر با INT8.
- گزینه ۲: ساده ولی PLAN بهینه‌سازی را خواسته و سرعت کمتر است.
- گزینه ۳: PLAN صریحاً می‌گوید «runtime اختصاصی chunk‌شده fast-dpdfnet پایتونی است و در نسخه 1 port نمی‌شود».
- گزینه ۴: PLAN می‌گوید «STFT را دستی پیاده نکن».

## تصمیم
گزینه ۱.
- زمان build (ابزار `tools/prepare-dpdfnet`): `fast-dpdfnet optimize --mode t1 --model <path>/baseline.onnx --output-dir ./models` خروجی `baseline_t1_fp32.onnx` و `baseline_t1_qint8.onnx` می‌دهد (README fast-dpdfnet، `src/fast_dpdfnet/cli.py:108-112` و `graph_opt.py:362-411`). این خروجی‌ها در `metadata_props` اصلی را کپی می‌کنند (`graph_opt.py:385-386, 405-406`).
- در runtime: `sherpa-onnx = "2.0.4"`، `OfflineSpeechDenoiserConfig { model: OfflineSpeechDenoiserModelConfig { dpdfnet: OfflineSpeechDenoiserDpdfNetModelConfig { model: Some(path), attenuation_limit_db } , num_threads, provider: Some("cpu"), .. } }`؛ برای streaming `OnlineSpeechDenoiserConfig { model: همان }` با `create/run/flush/reset/sample_rate/frame_shift_in_samples`.
- ورودی‌های مدل `baseline.onnx` در sherpa-onnx: `spec` و `state_in`؛ خروجی‌ها `spec_e` و `state_out` (تحلیل گراف دانلودشده از `speech-enhancement-models/dpdfnet_baseline.onnx`، ۸٬۷۹۱٬۰۳۵ بایت، sha256 `debaf0e8893479fca91b8b4c1eae8db195aa8980ccc9012f5809fde2b738151a`).
- metadata این فایل (خوانده‌شده از ONNX protobuf):
  - `model_type = dpdfnet`, `version = 1`, `profile = dpdfnet_16khz`
  - `sample_rate = 16000`, `n_fft = 320`, `hop_length = 160`, `window_length = 320`, `window_type = vorbis`, `normalized = 0`, `center = 1`, `pad_mode = reflect`
  - `freq_bins = 161`, `erb_bins = 32`, `spec_bins = 96`, `state_size = 38256`, `erb_norm_state_size = 32`, `spec_norm_state_size = 96`
  - `erb_norm_init`, `spec_norm_init` موجودند.
- این metadata همان چیزی است که sherpa-onnx در `offline-speech-denoiser-dpdfnet-model.cc` می‌خواند و validate می‌کند (`profile` باید یکی از `dpdfnet_16khz`, `dpdfnet2_8khz`, `dpdfnet8_8khz`, `dpdfnet2_48khz_hr`, `dpdfnet8_48khz_hr` باشد).
- ورودی fast-dpdfnet: `hub.py` در کد upstream نام `dpdfnet_baseline.onnx` را در پوشه `onnx/` می‌سازد ولی فایل واقعی در HF با نام `onnx/baseline.onnx` است؛ URL commit-pinned ما: `https://huggingface.co/Ceva-IP/DPDFNet/resolve/dd6818d00f50c836fed43a6243ebe49116de5964/onnx/baseline.onnx` (sha256 `371d26182aff0e1e0d31354e24c81f79cd57458f5a7dd003fc10a7ebf64255e0`، ۸٬۷۲۲٬۷۰۷ بایت) (sha256 `371d26182aff0e1e0d31354e24c81f79cd57458f5a7dd003fc10a7ebf64255e0`، ۸٬۷۲۲٬۷۰۷ بایت). در `tools/prepare-dpdfnet` مسیر فایل محلی را مستقیم به `--model` می‌دهیم تا به این bug وابسته نباشیم.
- نکته: `dpdfnet_baseline.onnx` در release sherpa-onnx (۸٬۷۹۱٬۰۳۵ بایت) کمی بزرگ‌تر از فایل Ceva (۸٬۷۲۲٬۷۰۷ بایت) است ولی همان گراف/متادیتای مورد انتظار sherpa-onnx را دارد؛ گراف آن ۶۵۱ node با ۳۳۹ initializer دارد. بررسی نام‌های مورد انتظار fast-dpdfnet در `graph_opt.py` (`model.enc.df_conv0.1.convs.0.weight`، `model.df_dec.df_convp.1.convs.0.weight`، `model.erb_fb`، `model.erb_inv_fb`) در این فایل موجود است. تأیید نهایی با اجرای واقعی `fast-dpdfnet optimize` در کارت ۲.
- نرخ خروجی پیش‌فرض ۱۶۰۰۰ Hz؛ با `denoiser.sample_rate()`/`sample_rate()` خوانده می‌شود. برای STT که 16kHz است تبدیل لازم نیست؛ بقیه با `ffmpeg` در host پایتون (رجوع به 008).
