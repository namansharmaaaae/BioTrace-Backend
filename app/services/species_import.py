"""Parse the team's species dataset from CSV. No database access here."""
import csv
import io

from pydantic import ValidationError

from ..schemas import SpeciesIn

MAX_ROWS = 2000
COLUMNS = tuple(SpeciesIn.model_fields)


class CsvFormatError(ValueError):
    """The file as a whole cannot be read (message is safe to show the admin)."""


def parse_species_csv(data: bytes) -> tuple[list[tuple[int, SpeciesIn]], list[tuple[int, str]]]:
    """Return ([(line, species)], [(line, error message)])."""
    try:
        text = data.decode("utf-8-sig")  # -sig: Excel adds a byte-order mark
    except UnicodeDecodeError:
        raise CsvFormatError('File is not UTF-8. In Excel use "CSV UTF-8 (Comma delimited)".') from None
    reader = csv.DictReader(io.StringIO(text, newline=""))
    rows: list[tuple[int, SpeciesIn]] = []
    errors: list[tuple[int, str]] = []
    try:
        header = [(name or "").strip().lower() for name in reader.fieldnames or []]
        if "common_name" not in header:
            raise CsvFormatError("The first line must be a header containing common_name")
        unknown = sorted({name for name in header if name not in COLUMNS})
        if unknown:
            raise CsvFormatError(
                f"Unknown columns: {', '.join(repr(n) for n in unknown)}. "
                f"Allowed: {', '.join(COLUMNS)}")
        if len(set(header)) != len(header):
            raise CsvFormatError("A column appears twice in the header")
        reader.fieldnames = header
        for count, raw in enumerate(reader, start=1):
            if count > MAX_ROWS:
                raise CsvFormatError(f"Too many rows (max {MAX_ROWS}); split the file")
            line = reader.line_num
            if None in raw:
                errors.append((line, "More values than columns; quote text that contains commas"))
                continue
            values = {k: v.strip() for k, v in raw.items() if v and v.strip()}
            if not values:
                continue  # blank line
            try:
                rows.append((line, SpeciesIn(**values)))
            except ValidationError as exc:
                errors.append((line, "; ".join(
                    f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())))
    except csv.Error as exc:
        raise CsvFormatError(f"Not a valid CSV file: {exc}") from None
    return rows, errors
