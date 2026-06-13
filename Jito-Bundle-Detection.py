import requests

# ==============================
# CONFIG
# ==============================

RPC_URL = "https://mainnet.helius-rpc.com/?api-key=9be9a286-a05d-4c83-a8e5-98a5dc81cc3f"

JITO_WALLETS = {
    "96gYZGLnJYVFmbjzopPSU6QiEV5fGqZNyN9nmNhvrZU5",
    "HFqU5x63VTqvQss8hp11i4wVV8bD44PvwucfZ2bU7gRe",
    "Cw8CFyM9FkoMi7K7Crf6HNQqf4uEMzpKw6QNghXLvLkY",
    "ADaUMid9yfUytqMBgopwjb2DTLSokTSzL1zt6iGPaS49",
    "DfXygSm4jCyNCybVYYK6DwvWqjKee8pbDmJGcLWNDXjh",
    "ADuUkR4vqLUMWXxW9gh6D6L8pMSawimctcNZ5pGwDcEt",
    "DttWaMuVvTiduZRnguLF7jNxTgiMBZ1hyAumKUiL2KRL",
    "3AVi9Tg9Uo68tJfuvoKvqKNWKkC5wPdSSdeBnizKZ6jT",
}


# ==============================
# FETCH TRANSACTION
# ==============================

def get_transaction(signature: str):
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getTransaction",
        "params": [
            signature,
            {
                "encoding": "jsonParsed",
                "maxSupportedTransactionVersion": 0,
            },
        ],
    }

    response = requests.post(RPC_URL, json=payload, timeout=30)
    response.raise_for_status()

    data = response.json()

    if "error" in data:
        raise Exception(f"RPC Error: {data['error']}")

    if data.get("result") is None:
        raise Exception("Transaction not found.")

    return data["result"]


# ==============================
# EXTRACT ALL ADDRESSES
# ==============================

def extract_all_addresses(tx: dict):
    addresses = set()

    # Main account keys
    account_keys = tx["transaction"]["message"].get("accountKeys", [])

    for key in account_keys:
        if isinstance(key, dict):
            pubkey = key.get("pubkey")
            if pubkey:
                addresses.add(pubkey)

    # Instructions
    instructions = tx["transaction"]["message"].get("instructions", [])

    for ins in instructions:
        parsed = ins.get("parsed")

        if isinstance(parsed, dict):
            info = parsed.get("info", {})

            for value in info.values():
                if isinstance(value, str):
                    addresses.add(value)

    # Inner instructions
    meta = tx.get("meta", {}) or {}

    for inner in meta.get("innerInstructions", []) or []:
        for ins in inner.get("instructions", []):

            parsed = ins.get("parsed")

            if isinstance(parsed, dict):
                info = parsed.get("info", {})

                for value in info.values():
                    if isinstance(value, str):
                        addresses.add(value)

    return addresses


# ==============================
# MAIN
# ==============================

def main():
    signature = input("Enter Transaction Signature: ").strip()

    try:
        tx = get_transaction(signature)

        all_addresses = extract_all_addresses(tx)

        found_wallets = sorted(
            wallet for wallet in JITO_WALLETS
            if wallet in all_addresses
        )

        print("\n===================================")
        print("Transaction Signature:")
        print(signature)
        print("===================================\n")

        if found_wallets:
            print("Jito Wallet Detected:\n")

            for wallet in found_wallets:
                print(wallet)

        else:
            print("No Jito wallet found in this transaction.")

    except Exception as e:
        print(f"\nError: {e}")


if __name__ == "__main__":
    main()