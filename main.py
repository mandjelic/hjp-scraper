import argparse
import requests

from bs4 import BeautifulSoup

def fetch_entry_html(word:str) -> str:
    response = requests.post(
        "https://hjp.znanje.hr/index.php?show=search",
        data={"word": word, "search": "Pretraga"},
        timeout=10,
    )
    response.raise_for_status()
    return response.text

def parse_definitions(soup: BeautifulSoup) -> list[str]:
    section = soup.select_one("#definicija")
    if section is None:
        return []
    rows = section.select("tr")
    if rows:
        return [row.get_text(" ", strip=True) for row in rows]

    text = section.get_text(" ", strip=True)
    return [text] if text else []

def main() -> None:
    parser = argparse.ArgumentParser(description="Look up a word on HJP..")
    parser.add_argument("word", help="Croatian word to look up.")
    args = parser.parse_args()
    html = fetch_entry_html(args.word)
    soup = BeautifulSoup(html, "html.parser")
    definitions = parse_definitions(soup)
    if not definitions:
        print(f"No definitions found for {args.word!r}.")
        return
    for definition in definitions:
        print(definition)

if __name__ == "__main__":
    main()
