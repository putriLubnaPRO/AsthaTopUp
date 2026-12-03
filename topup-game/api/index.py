import base64
import hashlib
import json
import os
import sys
import requests
import uuid
from flask import Flask, jsonify, render_template, request

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.append(CURRENT_DIR)

from catalog import CATALOG

app = Flask(__name__, template_folder="../templates")

# Environment Variables (isi di Vercel > Settings > Environment Variables)
TOKO_USER_CODE = os.environ.get("TOKO_USER_CODE", "")
TOKO_SECRET = os.environ.get("TOKO_SECRET", "")

MIDTRANS_SERVER_KEY = os.environ.get("MIDTRANS_SERVER_KEY", "")
# Midtrans baru memakai Signature Secret Key; jika kosong otomatis pakai Server Key
MIDTRANS_SIGNATURE_KEY = os.environ.get("MIDTRANS_SIGNATURE_KEY", "") or MIDTRANS_SERVER_KEY
# Ubah ke "production" jika sudah siap live (default: "sandbox")
MIDTRANS_MODE = os.environ.get("MIDTRANS_MODE", "sandbox").lower()
MIDTRANS_SNAP_URL = (
    "https://app.midtrans.com/snap/v1/transactions"
    if MIDTRANS_MODE == "production"
    else "https://app.sandbox.midtrans.com/snap/v1/transactions"
)

# Kode Voucher Promo Toko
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

    game, item = find_product(sku)
    if not item or not target_id:
        return jsonify({"success": False, "message": "Produk atau ID tujuan wajib diisi"}), 400

    if not MIDTRANS_SERVER_KEY:
        return (
            jsonify(
                {
                    "success": False,
                    "message": "MIDTRANS_SERVER_KEY belum diisi di Environment Variables Vercel.",
                }
            ),
            500,
        )

    discount, _ = calculate_discount(promo, item["price"])
    total_bayar = max(1000, item["price"] - discount)
    ref_id = f"ASTHA-{uuid.uuid4().hex[:8].upper()}"

    auth_token = base64.b64encode(f"{MIDTRANS_SERVER_KEY}:".encode()).decode()

    payload = {
        "transaction_details": {
            "order_id": ref_id,
            "gross_amount": total_bayar,
        },
        "item_details": [
            {
                "id": sku,
                "price": total_bayar,
                "quantity": 1,
                "name": f"{game['name']} - {item['name']}"[:50],
            }
        ],
        "customer_details": {
            "first_name": target_id[:40],
            "email": "buyer@asthatopup.id",
        },
        "custom_field1": sku,
        "custom_field2": target_id,
        "custom_field3": server_id,
    }

    try:
        res = requests.post(
            MIDTRANS_SNAP_URL,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Basic {auth_token}",
            },
            json=payload,
            timeout=15,
        )
        res_data = res.json()
        if res.status_code in (200, 201) and res_data.get("redirect_url"):
            return jsonify(
                {
                    "success": True,
                    "order_id": ref_id,
                    "token": res_data.get("token"),
                    "redirect_url": res_data.get("redirect_url"),
                }
            )
        return jsonify({"success": False, "message": res_data.get("error_messages", ["Gagal membuat transaksi Midtrans"])[0]}), res.status_code
    except requests.RequestException as exc:
        return jsonify({"success": False, "message": f"Gagal hubungi Midtrans: {exc}"}), 502


@app.route("/webhook/midtrans", methods=["POST"])
def midtrans_webhook():
    payload = request.get_json(silent=True) or {}
    order_id = str(payload.get("order_id", ""))
    status_code = str(payload.get("status_code", ""))
    gross_amount = str(payload.get("gross_amount", ""))
    incoming_sig = str(payload.get("signature_key", ""))

    # Verifikasi signature Midtrans: SHA512(order_id + status_code + gross_amount + SignatureKey)
    raw_sig = f"{order_id}{status_code}{gross_amount}{MIDTRANS_SIGNATURE_KEY}"
    expected_sig = hashlib.sha512(raw_sig.encode()).hexdigest()

    if not MIDTRANS_SIGNATURE_KEY or incoming_sig != expected_sig:
        return jsonify({"success": False, "message": "Invalid signature"}), 403

    trx_status = payload.get("transaction_status")
    fraud_status = payload.get("fraud_status", "accept")

    if trx_status in ("settlement", "capture") and fraud_status == "accept":
        sku = payload.get("custom_field1", "")
        target_id = payload.get("custom_field2", "")
        server_id = payload.get("custom_field3", "")

        if sku and target_id and TOKO_USER_CODE and TOKO_SECRET:
            requests.get(
                "https://api.tokovoucher.me/v1/transaksi",
                params={
                    "user_code": TOKO_USER_CODE,
                    "ref_id": order_id,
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
    return jsonify({"success": True})
