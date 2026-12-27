# tools/prepare-dpdfnet

Script زمان build (فقط وقتی که می‌خواهید مدل بهینه‌شده T=1 با
[fast-dpdfnet](https://github.com/suyash-singh101/fast-dpdfnet) بسازید).
در runtime استفاده نمی‌شود و host/هسته‌ها هیچ‌گاه این پکیج‌ها را import نمی‌کنند.

`prepare_dpdfnet.py` فقط wrapper نازک دور دستور رسمی است:

```bash
fast-dpdfnet optimize --mode t1 --model <baseline.onnx> --output-dir <out>
```

## پیش‌نیازها (نصب فقط با اجازه شما)

در یک venv جدا (مثلاً `~/fast-dpdfnet/.venv`) پکیج‌های `requirements.txt` این پوشه نصب می‌شوند.
`fast-dpdfnet 0.1.0` به `numpy` و `onnxruntime` وابسته است و برای `optimize` به `onnx` نیاز دارد.

## اجرا

```bash
# از روی مدل موجود در داده کاربر (پیش‌فرض: ~/.local/share/avakit/models/dpdfnet/dpdfnet_baseline.onnx)
python3 tools/prepare-dpdfnet/prepare_dpdfnet.py \
    --fast-dpdfnet ~/fast-dpdfnet/.venv/bin/fast-dpdfnet \
    --output-dir ~/avakit-data/models/dpdfnet-t1

# یا با مسیر صریح مدل و کپی خروجی داخل پوشه مدل نصب‌شده:
python3 tools/prepare-dpdfnet/prepare_dpdfnet.py \
    --model ~/avakit-data/models/dpdfnet/dpdfnet_baseline.onnx \
    --fast-dpdfnet ~/fast-dpdfnet/.venv/bin/fast-dpdfnet \
    --output-dir /tmp/dpdfnet-t1 \
    --then-copy-to ~/.local/share/avakit/models/dpdfnet/baseline
```

خروجی‌ها:
- `<stem>_t1_fp32.onnx`
- `<stem>_t1_qint8.onnx`

`--dry-run` فقط دستور را چاپ می‌کند.
اسکریپت هیچ مدلی را خودش دانلود نمی‌کند؛ اگر `--model` نباشد و فایل پیش‌فرض هم نباشد خطا می‌دهد.
