import os
import re
import subprocess
import tempfile
from PIL import Image
from pypdf import PdfReader, PdfWriter, PageObject
from pypdf.generic import (
    DecodedStreamObject, DictionaryObject, EncodedStreamObject,
    NameObject, NumberObject
)
from src.config import get_clean_host_env, logger
from src.core.geometry import configure_pypdf_limits


def convert_to_pdf_via_libreoffice(input_path, out_dir="/tmp"):
    """
    Converte qualquer documento suportado (.docx, .xlsx, .pptx, .odt, .txt, etc.)
    em PDF usando a instância headless do LibreOffice.
    """
    cmd = ["libreoffice", "--headless", "--convert-to", "pdf", input_path, "--outdir", out_dir]
    logger.info(f"Convertendo documento para PDF via LibreOffice: {input_path}")
    subprocess.check_call(cmd, env=get_clean_host_env())
    base = os.path.splitext(os.path.basename(input_path))[0]
    converted = os.path.join(out_dir, f"{base}.pdf")
    if os.path.exists(converted):
        return converted
    raise RuntimeError(f"Falha ao gerar arquivo PDF convertido em {converted}")


def _extract_page_sort_key(filepath):
    name = os.path.basename(filepath)
    m = re.search(r'-(\d+)\.[^.]+$', name)
    return int(m.group(1)) if m else 0


def _append_jpeg_page_to_writer(writer, jpeg_path, dpi):
    """
    Incorpora um JPEG diretamente como página PDF (/DCTDecode) sem descomprimir pixels RGB em RAM.
    """
    with Image.open(jpeg_path) as img:
        img_w, img_h = img.size
        mode = img.mode

    with open(jpeg_path, "rb") as jf:
        jpeg_bytes = jf.read()

    if mode == "L":
        color_space = NameObject("/DeviceGray")
    elif mode == "CMYK":
        color_space = NameObject("/DeviceCMYK")
    else:
        color_space = NameObject("/DeviceRGB")

    w_pt = (img_w * 72.0) / float(dpi)
    h_pt = (img_h * 72.0) / float(dpi)

    img_stream = EncodedStreamObject()
    img_stream._data = jpeg_bytes
    img_stream[NameObject("/Type")] = NameObject("/XObject")
    img_stream[NameObject("/Subtype")] = NameObject("/Image")
    img_stream[NameObject("/Width")] = NumberObject(img_w)
    img_stream[NameObject("/Height")] = NumberObject(img_h)
    img_stream[NameObject("/ColorSpace")] = color_space
    img_stream[NameObject("/BitsPerComponent")] = NumberObject(8)
    img_stream[NameObject("/Filter")] = NameObject("/DCTDecode")
    img_stream[NameObject("/Length")] = NumberObject(len(jpeg_bytes))

    img_ref = writer._add_object(img_stream)

    page = PageObject.create_blank_page(width=w_pt, height=h_pt)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): DictionaryObject({
            NameObject("/Im0"): img_ref,
        })
    })
    content_stream = DecodedStreamObject()
    content_stream.set_data(f"q\n{w_pt:.2f} 0 0 {h_pt:.2f} 0 0 cm\n/Im0 Do\nQ\n".encode("ascii"))
    page[NameObject("/Contents")] = writer._add_object(content_stream)
    writer.add_page(page)


def rasterize_pdf_to_images_pdf(
    input_pdf_path,
    output_pdf_path,
    dpi=300,
    grayscale=False,
    chunk_size=5,
    jpeg_quality=90,
    progress_callback=None,
):
    """
    Converte todas as páginas do documento PDF em imagens de alta resolução (em lotes pequenos)
    e reconstrói o PDF em streaming (/DCTDecode direto), mantendo uso baixo de RAM e /tmp
    mesmo em documentos com 100+ páginas.
    """
    configure_pypdf_limits()
    total_pages = len(PdfReader(input_pdf_path).pages)
    if total_pages == 0:
        raise RuntimeError("O documento PDF não possui páginas para rasterizar.")

    env = get_clean_host_env()
    writer = PdfWriter()
    processed = 0
    chunk_size = max(1, int(chunk_size))

    logger.info(
        "Rasterizando PDF em imagens (%d páginas, %d DPI, lote=%d, gray=%s)...",
        total_pages, dpi, chunk_size, grayscale,
    )

    with tempfile.TemporaryDirectory(prefix="gip_rast_") as tmp_dir:
        for start_p in range(1, total_pages + 1, chunk_size):
            end_p = min(total_pages, start_p + chunk_size - 1)
            prefix = os.path.join(tmp_dir, f"rast_{start_p}_{end_p}")

            cmd = [
                "pdftoppm",
                "-jpeg",
                "-jpegopt", f"quality={int(jpeg_quality)}",
                "-r", str(int(dpi)),
                "-f", str(start_p),
                "-l", str(end_p),
            ]
            if grayscale:
                cmd.append("-gray")
            cmd.extend([input_pdf_path, prefix])

            subprocess.check_call(cmd, env=env)

            rendered = sorted(
                [
                    os.path.join(tmp_dir, f)
                    for f in os.listdir(tmp_dir)
                    if f.startswith(f"rast_{start_p}_{end_p}") and f.endswith((".jpg", ".jpeg"))
                ],
                key=_extract_page_sort_key,
            )

            if not rendered:
                raise RuntimeError(f"Nenhuma página rasterizada no intervalo {start_p}-{end_p}.")

            for jpg_path in rendered:
                _append_jpeg_page_to_writer(writer, jpg_path, dpi=dpi)
                processed += 1
                try:
                    os.remove(jpg_path)
                except Exception:
                    pass

            if progress_callback:
                progress_callback(processed, total_pages)

    with open(output_pdf_path, "wb") as out_f:
        writer.write(out_f)

    logger.info(f"PDF rasterizado com sucesso gerado em {output_pdf_path} ({processed} páginas).")
    return output_pdf_path
