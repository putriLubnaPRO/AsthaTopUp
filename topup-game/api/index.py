import hashlib
import hmac
import json
import os
import sys
import uuid
import requests
from flask import Flask, jsonify, render_template, request

# Pastikan import catalog bekerja baik di Vercel maupun lokal
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.append(CURRENT_DIR)

from catalog import CATALOG

app = Flask(__name__, template_folder="../templates")

# Environment Variables (isi di Vercel Settings > Environment Variables)
TOKO_USER_CODE = os.environ.get("TOKO_USER_CODE", "")
TOKO_SECRET = os.environ.get("TOKO_SECRET", "")

TRIPAY_API_KEY = os.environ.get("TRIPAY_API_KEY", "")
TRIPAY_PRIVATE_KEY = os.environ.get("TRIPAY_PRIVATE_KEY", "")
TRIPAY_MERCHANT = os.environ.get("TRIPAY_MERCHANT", "")
# Ubah TRIPAY_MODE ke "production" jika sudah siap live (default: "sandbox")
TRIPAY_MODE = os.environ.get("TRIPAY_MODE", "sandbox").lower()
TRIPAY_BASE = (
    "https://tripay.co.id/api"
    if TRIPAY_MODE == "production"
    else "https://tripay.co.id/api-sandbox"
)

# Kode Voucher Promo Toko (bisa ditambah/ubah sesuka hati)
VOUCHERS = {
    "GRANDOPENING": {"discount": 2000, "min_spend": 10000},
    "HEMAT1K": {"discount": 1000, "min_spend": 5000},
    "MABAR5K": {"discount": 5000, "min_spend": 50000},
    "SULTAN15K": {"discount": 15000, "min_spend": 200000},
}


def find_product(sku):
    for game in CATALOG:
        for item in game["items"]:
            if item["sku"] == sku:
                return game, item
    return None, None


def calculate_discount(promo_code, price):
    code = (promo_code or "").strip().upper()
    if code not in VOUCHERS:
        return 0, "Kode voucher tidak ditemukan"
    v = VOUCHERS[code]
    if price < v["min_spend"]:
        return 0, f"Minimal belanja Rp {v['min_spend']:,}".replace(",", ".")
    return v["discount"], f"Voucher {code} aktif (-Rp {v['discount']:,})".replace(",", ".")


@app.route("/")
def home():
    return render_template("index.html", catalog=CATALOG, total_games=len(CATALOG))


@app.route("/api/check-voucher", methods=["POST"])
def check_voucher():
    data = request.get_json(silent=True) or {}
    sku = data.get("sku", "")
    promo = data.get("promo", "")

    _, item = find_product(sku)
    if not item:
        return jsonify({"valid": False, "message": "Pilih nominal item dulu"}), 400

    discount, message = calculate_discount(promo, item["price"])
    final_price = max(1000, item["price"] - discount)
    return jsonify(
        {
            "valid": discount > 0,
            "discount": discount,
            "final_price": final_price,
            "message": message,
        }
    )


@app.route("/api/order", methods=["POST"])
def create_order():
    data = request.get_json(silent=True) or {}
    sku = data.get("sku", "").strip()
    target_id = data.get("target_id", "").strip()
    server_id = data.get("server_id", "").strip()
    promo = data.get("promo", "").strip()
    method = data.get("method", "QRIS").strip().upper()

    game, item = find_product(sku)
    if not item or not target_id:
        return jsonify({"success": False, "message": "Produk atau ID tujuan wajib diisi"}), 400

    if not (TRIPAY_API_KEY and TRIPAY_PRIVATE_KEY and TRIPAY_MERCHANT):
        return (
            jsonify(
                {
                    "success": False,
                    "message": "API TriPay belum diisi di Environment Variables Vercel.",
                }
            ),
            500,
        )

    discount, _ = calculate_discount(promo, item["price"])
    total_bayar = max(1000, item["price"] - discount)
    ref_id = f"INV-{uuid.uuid4().hex[:8].upper()}"

    sign_str = f"{TRIPAY_MERCHANT}{ref_id}{total_bayar}"
    signature = hmac.new(
        TRIPAY_PRIVATE_KEY.encode(), sign_str.encode(), hashlib.sha256
    ).hexdigest()

    # Simpan metadata order di field sku/name agar terbaca saat webhook TriPay masuk
    packed_sku = f"{sku}|{target_id}|{server_id}"

    try:
        res = requests.post(
            f"{TRIPAY_BASE}/transaction/create",
            headers={"Authorization": f"Bearer {TRIPAY_API_KEY}"},
            json={
                "method": method,
                "merchant_ref": ref_id,
                "amount": total_bayar,
                "customer_name": target_id,
                "customer_email": "buyer@topupstore.id",
                "order_items": [
                    {
                        "sku": packed_sku,
                        "name": f"{game['name']} - {item['name']}",
                        "price": total_bayar,
                        "quantity": 1,
                    }
                ],
                "signature": signature,
            },
            timeout=15,
        )
        return jsonify(res.json()), res.status_code
    except requests.RequestException as exc:
        return jsonify({"success": False, "message": f"Gagal hubungi TriPay: {exc}"}), 502


@app.route("/webhook/tripay", methods=["POST"])
def tripay_webhook():
    callback_sig = request.headers.get("X-Callback-Signature", "")
    raw_body = request.get_data()
    expected_sig = hmac.new(
        TRIPAY_PRIVATE_KEY.encode(), raw_body, hashlib.sha256
    ).hexdigest()

    if not TRIPAY_PRIVATE_KEY or not hmac.compare_digest(callback_sig, expected_sig):
        return jsonify({"success": False, "message": "Invalid signature"}), 403

    payload = json.loads(raw_body)
    if payload.get("status") == "PAID":
        ref_id = payload.get("merchant_ref", "")
        order_items = payload.get("order_items") or []
        packed_sku = order_items[0].get("sku", "") if order_items else ""
        parts = packed_sku.split("|")

        sku = parts[0] if len(parts) > 0 else ""
        target_id = parts[1] if len(parts) > 1 else ""
        server_id = parts[2] if len(parts) > 2 else ""

        if sku and target_id and TOKO_USER_CODE and TOKO_SECRET:
            # Panggil API tokovoucher.me saat pembayaran TriPay sudah PAID
            requests.get(
                "https://api.tokovoucher.me/v1/transaksi",
                params={
                    "user_code": TOKO_USER_CODE,
                    "ref_id": ref_id,
                    "player_id": target_id,
                    "server_id": server_id,
                    "kode_produk": sku,
                    "secret": TOKO_SECRET,
                },
                timeout=15,
            )

    return jsonify({"success": True})


@app.route("/webhook/tokovoucher", methods=["POST", "GET"])
def tokovoucher_webhook():
    # Endpoint opsional untuk menerima update status dari tokovoucher.me
    return jsonify({"success": True})
