"""Jednorazowy skrypt logowania z widocznym oknem przeglądarki (omija CAPTCHA/2FA)."""
import asyncio
import os
from playwright.async_api import async_playwright

STORAGE_PATH = "data/browser/pepper_state.json"
TARGET_URL = "https://www.pepper.pl/"


async def main():
    os.makedirs(os.path.dirname(STORAGE_PATH), exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto(TARGET_URL)
        print("Zaloguj się ręcznie w oknie przeglądarki, a następnie naciśnij Enter tutaj...")
        input()
        await context.storage_state(path=STORAGE_PATH)
        await browser.close()
        print(f"Sesja zapisana w {STORAGE_PATH}")


if __name__ == "__main__":
    asyncio.run(main())
