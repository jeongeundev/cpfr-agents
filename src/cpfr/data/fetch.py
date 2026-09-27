"""Download the dunnhumby "Breakfast at the Frat" source file and convert it to parquet.

The file is (c) dunnhumby and offered for teaching and case studies, so it is
fetched locally and never committed.
"""

import io
import ssl
import sys
import urllib.request
import zipfile
from pathlib import Path

import certifi
import pandas as pd

URL = (
    "https://downloads.ctfassets.net/psj0p18eh7z1/7B4xI3FKcgMLak9Wm95IHC/"
    "3b63fe3d37bc7122d13524514be4ab51/dunnhumby_Breakfast-at-the-Frat.zip"
)
SHEETS = {
    "dh Store Lookup": "stores",
    "dh Products Lookup": "products",
    "dh Transaction Data": "transactions",
}


def convert(xlsx: Path, raw_dir: Path) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    for sheet, name in SHEETS.items():
        df = pd.read_excel(xlsx, sheet, header=1)
        df.columns = [c.lower() for c in df.columns]
        if "week_end_date" in df.columns:
            df["week_end_date"] = pd.to_datetime(df.week_end_date)
        df.to_parquet(raw_dir / f"{name}.parquet")


def fetch(raw_dir: Path) -> None:
    ctx = ssl.create_default_context(cafile=certifi.where())
    with urllib.request.urlopen(URL, context=ctx) as resp:
        archive = zipfile.ZipFile(io.BytesIO(resp.read()))
    member = next(n for n in archive.namelist() if n.endswith(".xlsx"))
    xlsx = raw_dir / "source.xlsx"
    raw_dir.mkdir(parents=True, exist_ok=True)
    xlsx.write_bytes(archive.read(member))
    convert(xlsx, raw_dir)


if __name__ == "__main__":
    fetch(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/raw"))
