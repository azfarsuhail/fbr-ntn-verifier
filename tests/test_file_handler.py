import io

import openpyxl
import pytest

from processors.file_handler import InputFileError, detect_identifier_column, read_input


def test_csv_input_keeps_leading_zeros():
    data = "Name,Tax No\nA,0900005\nB,91000-0000002-1\n".encode()
    df = read_input("in.csv", data)
    assert df["Tax No"].tolist() == ["0900005", "91000-0000002-1"]
    assert detect_identifier_column(df) == "Tax No"


def test_excel_input_text_and_numeric_cells():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Customer", "Registration"])
    ws.append(["A", "0900005"])        # text cell
    ws.append(["B", 9100000000021])    # numeric cell
    ws.append([None, None])            # blank row is dropped
    buf = io.BytesIO()
    wb.save(buf)
    df = read_input("in.xlsx", buf.getvalue())
    assert df["Registration"].tolist() == ["0900005", "9100000000021"]
    assert detect_identifier_column(df) == "Registration"


def test_detects_column_without_header_hint():
    df = read_input("in.csv", b"col1,col2\nfoo,9000001\nbar,9000002\n")
    assert detect_identifier_column(df) == "col2"


def test_unsupported_format():
    with pytest.raises(InputFileError, match="Unsupported"):
        read_input("in.pdf", b"%PDF")


def test_too_many_rows():
    data = ("ntn\n" + "9000001\n" * 1001).encode()
    with pytest.raises(InputFileError, match="limit"):
        read_input("in.csv", data)


def test_corrupted_excel():
    with pytest.raises(InputFileError, match="Could not read"):
        read_input("in.xlsx", b"not really excel")
