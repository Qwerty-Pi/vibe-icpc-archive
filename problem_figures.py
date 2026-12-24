"""Figure references and vector crops from the original problem PDF."""

import re

import pymupdf
from markupsafe import Markup

FIGURE_NUMBER = re.compile(r"[1-9][0-9]{0,8}")
FIGURE_MARKER = re.compile(r"<figure>(" + FIGURE_NUMBER.pattern + r")</figure>")


def validate_figures(figures, page_count):
    if not isinstance(figures, list):
        raise ValueError("Provide figures as an ordered array.")
    validated = []
    for number, item in enumerate(figures, 1):
        if not isinstance(item, dict):
            raise ValueError(f"Figure {number} must be an object.")
        page, bbox = item.get("page"), item.get("bbox")
        alt, caption = item.get("alt", ""), item.get("caption", "")
        if type(page) is not int or not 1 <= page <= page_count:
            raise ValueError(f"Figure {number} needs a page number within the problem PDF.")
        if (not isinstance(bbox, list) or len(bbox) != 4
                or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in bbox)
                or bbox[0] >= bbox[2] or bbox[1] >= bbox[3]):
            raise ValueError(f"Figure {number} needs a normalized [left, top, right, bottom] bounding box.")
        if not isinstance(alt, str) or not isinstance(caption, str):
            raise ValueError(f"Figure {number} alt text and caption must be strings.")
        validated.append({"page": page, "bbox": bbox, "alt": alt, "caption": caption})
    return validated


def embed_figures(html, figures):
    if not html:
        return html

    def render_marker(match):
        index = int(match[1]) - 1
        if index >= len(figures):
            return ""
        figure = figures[index]
        caption = Markup("<figcaption>{}</figcaption>").format(figure["caption"]) if figure["caption"] else ""
        return Markup('<figure><img src="{}" alt="{}" loading="lazy">{}</figure>').format(
            figure["url"], figure["alt"], caption,
        )

    return Markup(FIGURE_MARKER.sub(render_marker, str(html)))


def crop_figure_svg(path, page_index, bbox):
    """Crop in the displayed page's coordinate system and keep vector output."""
    with pymupdf.open(path) as document:
        page = document[page_index]
        bounds = page.rect
        left, top, right, bottom = bbox
        displayed = pymupdf.Rect(left * bounds.width, top * bounds.height,
                                 right * bounds.width, bottom * bounds.height)
        unrotated = bounds * page.derotation_matrix
        crop = displayed * page.derotation_matrix * unrotated.torect(page.cropbox)
        page.set_cropbox(crop & page.cropbox)
        return page.get_svg_image(text_as_path=True)
