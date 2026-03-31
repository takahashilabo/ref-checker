from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import httpx

DOI_PATTERN = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+", re.IGNORECASE)
TRAILING_PUNCTUATION = ".,;:)]}>\"'"
DEFAULT_HEADERS = {
    "User-Agent": "ref-checker/0.1.0 (mailto:unknown@example.com)",
    "Accept": "text/html,application/xhtml+xml",
}

Status = Literal["OK", "INVALID", "NO_DOI", "ERROR"]


@dataclass(slots=True)
class LineCheckResult:
    line_number: int
    dois: list[str]
    status: Status
    detail: str
    http_status: int | None = None
    target_url: str | None = None
    source_line: str | None = None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Check whether DOIs found in each line of a reference list resolve."
    )
    parser.add_argument(
        "input",
        nargs="?",
        default="ref",
        help="Path to the reference file. Defaults to ./ref",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Timeout in seconds for each DOI lookup. Default: 10",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=8,
        help="Maximum number of concurrent DOI lookups. Default: 8",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print results as JSON.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Include the original source line in the output.",
    )
    return parser.parse_args()


def extract_dois(line: str) -> list[str]:
    matches = DOI_PATTERN.findall(line)
    seen: set[str] = set()
    dois: list[str] = []

    for match in matches:
        doi = match.rstrip(TRAILING_PUNCTUATION)
        doi_key = doi.lower()
        if doi and doi_key not in seen:
            seen.add(doi_key)
            dois.append(doi)

    return dois


class DoiResolver:
    def __init__(self, timeout: float) -> None:
        self._timeout = timeout
        self._cache: dict[str, LineCheckResult] = {}

    async def resolve(self, client: httpx.AsyncClient, doi: str) -> LineCheckResult:
        cached = self._cache.get(doi.lower())
        if cached is not None:
            return cached

        url = f"https://doi.org/{doi}"
        try:
            response = await client.head(url, follow_redirects=False)
            if response.status_code in {405, 403}:
                response = await client.get(url, follow_redirects=False)
        except httpx.HTTPError as exc:
            result = LineCheckResult(
                line_number=0,
                dois=[doi],
                status="ERROR",
                detail=str(exc),
            )
            self._cache[doi.lower()] = result
            return result

        result = self._build_result_from_response(doi, response)
        self._cache[doi.lower()] = result
        return result

    def _build_result_from_response(self, doi: str, response: httpx.Response) -> LineCheckResult:
        location = response.headers.get("location")
        status_code = response.status_code
        if 200 <= status_code < 400:
            return LineCheckResult(
                line_number=0,
                dois=[doi],
                status="OK",
                detail="DOI resolved successfully",
                http_status=status_code,
                target_url=location or str(response.url),
            )

        if status_code == 404:
            return LineCheckResult(
                line_number=0,
                dois=[doi],
                status="INVALID",
                detail="DOI was not found by doi.org",
                http_status=status_code,
                target_url=location,
            )

        return LineCheckResult(
            line_number=0,
            dois=[doi],
            status="ERROR",
            detail=f"Unexpected response from doi.org: HTTP {status_code}",
            http_status=status_code,
            target_url=location,
        )


async def check_references(
    path: Path,
    timeout: float,
    concurrency: int,
    verbose: bool,
) -> list[LineCheckResult]:
    lines = path.read_text(encoding="utf-8").splitlines()
    resolver = DoiResolver(timeout=timeout)
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async with httpx.AsyncClient(timeout=timeout, headers=DEFAULT_HEADERS) as client:
        async def check_line(line_number: int, line: str) -> LineCheckResult:
            dois = extract_dois(line)
            source_line = line if verbose else None

            if not dois:
                return LineCheckResult(
                    line_number=line_number,
                    dois=[],
                    status="NO_DOI",
                    detail="No DOI found in line",
                    source_line=source_line,
                )

            async with semaphore:
                resolved = await asyncio.gather(
                    *(resolver.resolve(client, doi) for doi in dois)
                )

            statuses = [item.status for item in resolved]
            status: Status
            if any(item.status == "ERROR" for item in resolved):
                status = "ERROR"
            elif any(item.status == "INVALID" for item in resolved):
                status = "INVALID"
            else:
                status = "OK"

            detail = "; ".join(f"{item.dois[0]}: {item.detail}" for item in resolved)
            http_status = next((item.http_status for item in resolved if item.http_status), None)
            target_url = next((item.target_url for item in resolved if item.target_url), None)
            return LineCheckResult(
                line_number=line_number,
                dois=dois,
                status=status,
                detail=detail,
                http_status=http_status,
                target_url=target_url,
                source_line=source_line,
            )

        tasks = [check_line(index, line) for index, line in enumerate(lines, start=1)]
        return await asyncio.gather(*tasks)


def format_table(results: list[LineCheckResult], verbose: bool) -> str:
    headers = ["Line", "Status", "DOI", "HTTP", "Detail"]
    rows: list[list[str]] = []

    for result in results:
        doi_text = ", ".join(result.dois) if result.dois else "-"
        rows.append(
            [
                str(result.line_number),
                result.status,
                doi_text,
                str(result.http_status or "-"),
                result.detail,
            ]
        )
        if verbose and result.source_line is not None:
            rows.append(["", "", "", "", f"Source: {result.source_line}"])

    widths = [len(header) for header in headers]
    for row in rows:
        widths = [max(width, len(cell)) for width, cell in zip(widths, row)]

    def format_row(row: list[str]) -> str:
        return "  ".join(cell.ljust(width) for cell, width in zip(row, widths))

    output = [format_row(headers), format_row(["-" * width for width in widths])]
    output.extend(format_row(row) for row in rows)
    return "\n".join(output)


def summarize(results: list[LineCheckResult]) -> str:
    counts = {
        "OK": 0,
        "INVALID": 0,
        "NO_DOI": 0,
        "ERROR": 0,
    }
    for result in results:
        counts[result.status] += 1

    return (
        "Summary: "
        f"total={len(results)} ok={counts['OK']} invalid={counts['INVALID']} "
        f"no_doi={counts['NO_DOI']} errors={counts['ERROR']}"
    )


def exit_code_for(results: list[LineCheckResult]) -> int:
    if any(result.status == "ERROR" for result in results):
        return 2
    if any(result.status in {"INVALID", "NO_DOI"} for result in results):
        return 1
    return 0


async def async_main() -> int:
    args = parse_args()
    path = Path(args.input)
    if not path.exists():
        print(f"Input file not found: {path}", file=sys.stderr)
        return 2

    results = await check_references(
        path=path,
        timeout=args.timeout,
        concurrency=args.concurrency,
        verbose=args.verbose,
    )

    if args.json:
        print(json.dumps([asdict(result) for result in results], ensure_ascii=False, indent=2))
    else:
        print(format_table(results, verbose=args.verbose))
        print()
        print(summarize(results))

    return exit_code_for(results)


def main() -> int:
    return asyncio.run(async_main())


if __name__ == "__main__":
    raise SystemExit(main())