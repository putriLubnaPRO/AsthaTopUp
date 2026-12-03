import hashlib
import hmac
import json
import os
import uuid
import requests
from flask import Flask, jsonify, render_template, request

app = Flask(__name__, template_folder="../templates")

# Ambil rahasia dari Environment Variables di dashboard Vercel
DIGIFLAZZ_USER = os.environ.get("DIGIFLAZZ_USER", "")
DIGIFLAZZ_KEY = os.environ.get("DIGIFLAZZ_KEY", "")
TRIPAY_API_KEY = os.environ.get("TRIPAY_API_KEY", "")
TRIPAY_PRIVATE_KEY = os.environ.get("TRIPAY_PRIVATE_KEY", "")
TRIPAY_MERCHANT = os.environ.get("TRIPAY_MERCHANT", "")

# Contoh katalog produk & voucher (untuk produksi, simpan di tabel Supabase)
PRODUCTS = {
    "ML86": {"name": "86 Diamonds MLBB", "price": 22000},
    "FF140": {"name": "140 Diamonds Free Fire", "price": 19500},
    "GP50": {"name": "Voucher Google Play 50K", "price": 51000},
}
VOUCHERS = {
    "HEMAT2K": 2000,
    "MABAR5K": 5000,
}

@app.route("/")
def home():
    return render_template("index.html", products=PRODUCTS)

@app.route("/api/order", methods=["POST"])
def create_order():
    data = request.json
    sku = data.get("sku")
    target_id = data.get("target_id")
    promo = data.get("promo", "").strip().upper()

    if sku not in PRODUCTS or not target_id:
        return jsonify({"error": "Produk atau ID Game tidak valid"}), 400

    harga = PRODUCTS[sku]["price"]
    diskon = VOUCHERS.get(promo, 0)
    total_bayar = max(1000, harga - diskon)

    # Gabungkan sku & target_id di merchant_ref atau simpan ke Supabase
    ref_id = f"INV-{uuid.uuid4().hex[:8].upper()}"

    # Signature TriPay: HMAC-SHA256(merchant_code + merchant_ref + amount)
    sign_str = f"{TRIPAY_MERCHANT}{ref_id}{total_bayar}"
    signature = hmac.new(
        TRIPAY_PRIVATE_KEY.encode(), sign_str.encode(), hashlib.sha256
    ).hexdigest()

    # Request transaksi QRIS ke TriPay (ganti ke tripay.co.id/api jika sudah live)
    res = requests.post(
        "https://tripay.co.id/api-sandbox/transaction/create",
        headers={"Authorization": f"Bearer {TRIPAY_API_KEY}"},
        json={
            "method": "QRIS",
            "merchant_ref": ref_id,
            "amount": total_bayar,
            "customer_name": target_id,
            "customer_email": "customer@example.com",
            "order_items": [{"sku": sku, "name": PRODUCTS[sku]["name"], "price": total_bayar, "quantity": 1}],
            "signature": signature,
        },
        timeout=15,
    )
    return jsonify(res.json())

@app.route("/webhook/tripay", methods=["POST"])
def tripay_webhook():
    # 1. Wajib verifikasi signature callback dari TriPay
    callback_sig = request.headers.get("X-Callback-Signature", "")
    raw_body = request.get_data()
    expected_sig = hmac.new(
        TRIPAY_PRIVATE_KEY.encode(), raw_body, hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(callback_sig, expected_sig):
        return jsonify({"success": False, "message": "Invalid signature"}), 403

    payload = json.loads(raw_body)
    if payload.get("status") == "PAID":
        ref_id = payload["merchant_ref"]
        # Ambil sku & target_id asli dari database Supabase berdasarkan ref_id
        sku = "ML86"
        target_id = "12345678"

        # 2. Tembak API Digiflazz: sign = md5(username + apiKey + ref_id)
        digi_sign = hashlib.md5(
            f"{DIGIFLAZZ_USER}{DIGIFLAZZ_KEY}{ref_id}".encode()
        ).hexdigest()

        requests.post(
            "https://api.digiflazz.com/v1/transaction",
            json={
                "username": DIGIFLAZZ_USER,
                "buyer_sku_code": sku,
                "customer_no": target_id,
                "ref_id": ref_id,
                "sign": digi_sign,
            },
            timeout=15,
        )

    return jsonify({"success": True})
