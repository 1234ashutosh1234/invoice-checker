"""Unit tests for file signature, MIME type, and upload size validation."""

import pytest

from app.extractor import (
    MAX_FILE_SIZE_BYTES,
    FileTooLargeError,
    InvalidFileError,
    UnsupportedFileError,
    detect_file_signature,
    validate_upload,
)

PDF_HEADER = b"%PDF-1.7\n%sample"
PNG_HEADER = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
JPEG_HEADER = b"\xff\xd8\xff\xe0\x00\x10JFIF"


def test_valid_signatures_detected_and_validated() -> None:
    assert detect_file_signature(PDF_HEADER) == "application/pdf"
    assert detect_file_signature(PNG_HEADER) == "image/png"
    assert detect_file_signature(JPEG_HEADER) == "image/jpeg"

    assert validate_upload(PDF_HEADER, "application/pdf") == "application/pdf"
    assert validate_upload(PNG_HEADER, "image/png") == "image/png"
    assert validate_upload(JPEG_HEADER, "image/jpeg") == "image/jpeg"


def test_mime_aliases_parameters_and_generic_headers_accepted() -> None:
    assert validate_upload(JPEG_HEADER, "image/jpg") == "image/jpeg"
    assert validate_upload(PDF_HEADER, "application/pdf; charset=binary") == "application/pdf"
    assert validate_upload(PNG_HEADER, "application/octet-stream") == "image/png"
    assert validate_upload(PDF_HEADER, "") == "application/pdf"
    assert validate_upload(PDF_HEADER, None) == "application/pdf"


def test_empty_upload_raises_invalid_file_error() -> None:
    with pytest.raises(InvalidFileError) as exc_info:
        validate_upload(b"", "application/pdf")
    assert exc_info.value.status_code == 400


def test_unsupported_signatures_and_mime_types_rejected() -> None:
    assert detect_file_signature(b"GIF89a...") is None
    assert detect_file_signature(b"Plain text masquerading as PDF") is None

    # Spoofed extension/header: text content claiming to be PDF.
    with pytest.raises(UnsupportedFileError) as exc_info:
        validate_upload(b"Vendor: Acme Corp\nTotal: 100.00", "application/pdf")
    assert exc_info.value.status_code == 415

    # Unsupported declared MIME type even with PDF bytes.
    with pytest.raises(UnsupportedFileError) as exc_info:
        validate_upload(PDF_HEADER, "text/plain")
    assert exc_info.value.status_code == 415


def test_mismatched_mime_type_and_file_signature_rejected() -> None:
    with pytest.raises(UnsupportedFileError, match="does not match"):
        validate_upload(PNG_HEADER, "image/jpeg")

    with pytest.raises(UnsupportedFileError, match="does not match"):
        validate_upload(PDF_HEADER, "image/png")


def test_ten_megabyte_file_size_limit() -> None:
    exact_limit_pdf = PDF_HEADER + b"0" * (MAX_FILE_SIZE_BYTES - len(PDF_HEADER))
    assert len(exact_limit_pdf) == MAX_FILE_SIZE_BYTES
    assert validate_upload(exact_limit_pdf, "application/pdf") == "application/pdf"

    oversized_pdf = PDF_HEADER + b"0" * (MAX_FILE_SIZE_BYTES + 1 - len(PDF_HEADER))
    assert len(oversized_pdf) == MAX_FILE_SIZE_BYTES + 1
    with pytest.raises(FileTooLargeError) as exc_info:
        validate_upload(oversized_pdf, "application/pdf")
    assert exc_info.value.status_code == 413
