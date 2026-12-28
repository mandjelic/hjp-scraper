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

def main() -> None:
    parser = argparse.ArgumentParser(description="Look up a word on HJP..")
    parser.add_argument("word", help="Croatian word to look up.")
    args = parser.parse_args()

    html = fetch_entry_html(args.word)
    soup = BeautifulSoup(html, "html.parser")
    response = requests.get(
        "https://hjp.znanje.hr/hjp_ajax.php",
        params={"term": args.word},
        timeout=10,
    )
    response.raise_for_status()
    print(response.json())
    rows = soup.select("#definicija tr")
    for row in rows:
        print(row.get_text(" ", strip=True))

if __name__ == "__main__":
    main()
