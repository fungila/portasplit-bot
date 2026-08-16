import asyncio
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import resend
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

STATE_FILE = Path("/tmp/portasplit_state.json")

SITES = [
    {
        "name": "Darty",
        "url": "https://www.darty.com/nav/achat/gros_electromenager/chauffage_climatisation/climatiseur/midea_mmcs-12hrn8-qrd0.html",
        "unavailable": ["produit indisponible", "bientôt de retour en stock"],
        "available": ["ajouter au panier", "disponible en livraison"],
    },
    {
        "name": "Boulanger",
        "url": "https://www.boulanger.com/ref/1216685",
        "unavailable": ["produit indisponible", "indisponible"],
        "available": ["ajouter au panier"],
    },
    {
        "name": "Amazon",
        "url": "https://www.amazon.fr/dp/B0CY2YW8BT",
        "unavailable": ["actuellement indisponible", "temporairement en rupture de stock"],
        "available": ["ajouter au panier", "acheter maintenant", "en stock"],
    },
    {
        "name": "Leroy Merlin",
        "url": "https://www.leroymerlin.fr/produits/climatiseur-split-mobile-reversible-portasplit-midea-par-optimea-93857579.html",
        "unavailable": ["produit indisponible", "indisponible", "rupture de stock"],
        "available": ["ajouter au panier"],
    },
    {
        "name": "Fnac",
        "url": "https://www.fnac.com/MIDEA-Climatiseur-Split-Mobile-Reversible-Froid-Chaud-3500W-12000BTU-WiFi-deshumidificateur-ventilateur-jusqu-a-40m2-kit-fenetre-inclus/a21457105/w-4",
        "unavailable": ["ce produit n'est plus en vente", "indisponible"],
        "available": ["ajouter au panier", "en stock"],
    },
    {
        "name": "JBS Électroménager",
        "url": "https://jbs-electromenager.com/products/climatiseur-mobile-midea-mmcs-12hrn8-qrd0",
        "unavailable": ["épuisé", "rupture de stock"],
        "available": ["ajouter au panier"],
    },
]

def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()

def load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"available": {}}

def save_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

def normalise(text: str) -> str:
    return " ".join(text.lower().split())

def extract_price(text: str) -> Optional[str]:
    # Un prix aperçu, à titre indicatif.
    matches = re.findall(r"\b(?:\d{1,3}(?:[ .]\d{3})*|\d+)(?:[,.]\d{2})?\s*€", text)
    return matches[0] if matches else None

def classify(text: str, site: dict):
    t = normalise(text)
    for term in site["unavailable"]:
        if term in t:
            return False, f"motif indisponible: {term}"
    for term in site["available"]:
        if term in t:
            return True, f"motif disponible: {term}"
    return False, "état non reconnu"

def send_email(subject: str, html: str):
    key = env("RESEND_API_KEY")
    to_email = env("ALERT_EMAIL")
    from_email = env("FROM_EMAIL", "PortaSplit Bot <onboarding@resend.dev>")

    if not key:
        raise RuntimeError("RESEND_API_KEY manquante")
    if not to_email:
        raise RuntimeError("ALERT_EMAIL manquante")

    resend.api_key = key
    params = {
        "from": from_email,
        "to": [to_email],
        "subject": subject,
        "html": html,
    }
    result = resend.Emails.send(params)
    print("Email envoyé:", result)

def send_test_email():
    send_email(
        "✅ Test PortaSplit Bot",
        """
        <h2>Le bot PortaSplit fonctionne 🎉</h2>
        <p>Si tu reçois ce message, Render et Resend communiquent correctement.</p>
        <p>Tu peux maintenant désactiver <b>TEST_EMAIL</b> pour lancer la surveillance.</p>
        """
    )

def stock_email(site, price):
    when = datetime.now(timezone.utc).strftime("%d/%m/%Y à %H:%M UTC")
    price_html = f"<p><b>Prix aperçu :</b> {price}</p>" if price else ""
    return f"""
    <h2>🔥 Midea PortaSplit détecté disponible</h2>
    <p><b>Magasin :</b> {site['name']}</p>
    {price_html}
    <p><b>Détection :</b> {when}</p>
    <p><a href="{site['url']}" style="font-size:18px">Voir le produit maintenant</a></p>
    <p style="color:#666">La disponibilité peut changer très vite. Vérifie le prix, le vendeur,
    la livraison et les conditions directement sur le site marchand.</p>
    """

async def inspect(context, site):
    page = await context.new_page()
    try:
        await page.goto(site["url"], wait_until="domcontentloaded", timeout=35_000)
        await page.wait_for_timeout(3500)
        text = await page.locator("body").inner_text(timeout=12_000)
        available, detail = classify(text, site)
        return {
            "available": available,
            "detail": detail,
            "price": extract_price(text)
        }
    except PlaywrightTimeoutError:
        return {"available": False, "detail": "timeout", "price": None}
    except Exception as exc:
        return {"available": False, "detail": f"{type(exc).__name__}: {exc}", "price": None}
    finally:
        await page.close()

async def main():
    if env("TEST_EMAIL", "false").lower() == "true":
        print("Mode TEST_EMAIL actif.")
        send_test_email()
        print("Test terminé. Mets TEST_EMAIL=false dans Render pour démarrer la surveillance.")
        return

    interval = max(60, int(env("CHECK_INTERVAL", "180")))
    state = load_state()

    print(f"Surveillance PortaSplit démarrée. Intervalle: {interval}s")

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"]
        )

        while True:
            context = await browser.new_context(locale="fr-FR")
            try:
                print("\n--- Vérification", datetime.now().isoformat(timespec="seconds"), "---")
                for site in SITES:
                    result = await inspect(context, site)
                    print(site["name"], "=>", result["detail"], result["price"] or "")

                    previous = bool(state["available"].get(site["name"], False))
                    current = bool(result["available"])

                    if current and not previous:
                        try:
                            send_email(
                                f"🔥 PortaSplit disponible chez {site['name']}",
                                stock_email(site, result["price"])
                            )
                        except Exception as exc:
                            print("Erreur email:", exc)

                    state["available"][site["name"]] = current
                    save_state(state)
                    await asyncio.sleep(2)
            finally:
                await context.close()

            await asyncio.sleep(interval)

if __name__ == "__main__":
    asyncio.run(main())
