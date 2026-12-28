import argparse
import json
import mimetypes
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from jinja2 import Environment, FileSystemLoader, select_autoescape
from PIL import Image, ImageOps
from playwright.sync_api import sync_playwright

from .journal import groups, read_journal

CSS_WIDTH = 1080
SCALE = 2
RENDER_ORIGIN = "https://echo-render.invalid"
TEMPLATES = Environment(
    loader=FileSystemLoader(Path(__file__).with_name("templates")),
    autoescape=select_autoescape(["html"]),
)


def render_journal(journal, image_paths, destination, font=None, *, pdf=False):
    photo_names = {}
    for day in journal["days"]:
        for entry in day["entries"]:
            for asset_id in entry["asset_ids"]:
                if asset_id not in photo_names:
                    photo_names[asset_id] = f"{len(photo_names)}.jpg"

    photos = destination / "photos"
    photos.mkdir(parents=True)
    for asset_id, name in photo_names.items():
        with Image.open(image_paths[asset_id]) as original:
            photo = ImageOps.exif_transpose(original)
            photo.thumbnail((2160, 1620), Image.Resampling.LANCZOS)
            if "A" in photo.getbands() or "transparency" in photo.info:
                alpha = photo.convert("RGBA")
                photo = Image.new("RGB", alpha.size, "white")
                photo.paste(alpha, mask=alpha.getchannel("A"))
            photo.convert("RGB").save(photos / name, quality=88, optimize=True)

    html = TEMPLATES.get_template("journal.html").render(
        journal=journal, photos=photo_names, font=bool(font), groups=groups,
    )
    (destination / "index.html").write_text(html, encoding="utf-8")
    resources = {"/": destination / "index.html"}
    resources.update({f"/photos/{name}": photos / name for name in photo_names.values()})
    if font:
        resources["/font"] = font

    def serve(route):
        url = urlsplit(route.request.url)
        resource = resources.get(unquote(url.path)) if f"{url.scheme}://{url.netloc}" == RENDER_ORIGIN else None
        if resource is None:
            route.abort()
            return
        content_type = mimetypes.guess_type(resource.name)[0] or "application/octet-stream"
        if resource.suffix == ".html":
            content_type = "text/html; charset=utf-8"
        route.fulfill(path=str(resource), content_type=content_type)

    picture = destination / "journal.png"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=["--disable-dev-shm-usage"])
        try:
            page = browser.new_page(device_scale_factor=SCALE, viewport={"width": CSS_WIDTH, "height": 900})
            page.route("**/*", serve)
            page.goto(RENDER_ORIGIN + "/", wait_until="load")
            page.evaluate("""async () => {
                await document.fonts.ready;
                await Promise.all(Array.from(document.images, image => image.decode()));
                if (document.fonts.size && !Array.from(document.fonts).every(font => font.status === 'loaded')) {
                    throw new Error('Journal font could not load');
                }
            }""")
            page.screenshot(path=picture, full_page=True, timeout=60_000)
            if pdf:
                page.pdf(path=destination / "journal.pdf", format="A4", print_background=True)
        finally:
            browser.close()
    with Image.open(picture) as image:
        return image.size


def main():
    parser = argparse.ArgumentParser(description="从已校验的日志 JSON 输出长图，可一并导出 PDF")
    parser.add_argument("journal", type=Path)
    parser.add_argument("images", type=Path, help="资产 ID 到本地照片路径的 JSON 对象")
    parser.add_argument("output", type=Path, help="新建输出目录")
    parser.add_argument("--font", type=Path)
    parser.add_argument("--pdf", action="store_true")
    options = parser.parse_args()
    from media import Journal

    if options.output.exists():
        parser.error("输出目录已存在")
    journal = read_journal(Journal, json.loads(options.journal.read_text("utf-8-sig")))
    mapping = json.loads(options.images.read_text("utf-8-sig"))
    images = {
        asset_id: (options.images.resolve().parent / source).resolve(strict=True)
        for asset_id, source in mapping.items()
    }
    with TemporaryDirectory(dir=options.output.resolve().parent) as temporary:
        result = Path(temporary) / "journal"
        width, height = render_journal(journal, images, result, options.font, pdf=options.pdf)
        if options.font:
            (result / "font").write_bytes(options.font.read_bytes())
        result.rename(options.output)
    print(f"{width} × {height}")


if __name__ == "__main__":
    main()
