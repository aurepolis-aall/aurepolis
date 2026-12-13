#!/usr/bin/env python3
"""Actualiza usuarios.json leyendo exclusivamente el tema oficial de Legacy."""

from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

TOPIC_URL = "https://academialegacy.activoforo.com/t5482-lista-oficial-de-usuarios"
TOPIC_HOST = "academialegacy.activoforo.com"
TOPIC_PATH = "/t5482-lista-of-usuarios"
OUTPUT = "usuarios.json"
HEADERS = {
    "User-Agent": "LegacyUserListBot/1.0 (+https://github.com/aurepolis-aall/aurepolis)",
    "Accept-Language": "es-CL,es;q=0.9,en;q=0.5",
}
TIMEOUT = 25
MAX_PAGES = 100

# Solo se consideran publicaciones reales con el texto completo «Presente» o «Presente.».

LABELS = {
    "raza": ("raza",),
    "clase": ("clase",),
    "sexo": ("sexo", "género", "genero"),
    "mensajes": ("mensajes", "posts", "publicaciones"),
    "monedas": ("monedas", "moneda", "coins"),
}


def clean(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def allowed_topic_url(url: str) -> bool:
    """Permite solo HTTPS del host y ruta del tema oficial (con query opcional)."""
    try:
        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower().rstrip(".")
        path = parsed.path.rstrip("/")
        # Valores literales deliberados para evitar discrepancias entre constantes.
        return (
            parsed.scheme.lower() == "https"
            and host == "academialegacy.activoforo.com"
            and path == "/t5482-lista-oficial-de-usuarios"
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
        )
    except (TypeError, ValueError):
        return False

def fetch_page(session: requests.Session, url: str) -> str:
    if not allowed_topic_url(url):
        parsed = urlparse(url)
        raise RuntimeError(
            f"URL inicial rechazada: scheme={parsed.scheme!r}, host={parsed.hostname!r}, "
            f"path={parsed.path!r}. URL={url!r}"
        )
    response = session.get(url, headers=HEADERS, timeout=TIMEOUT, allow_redirects=True)
    response.raise_for_status()
    if not allowed_topic_url(response.url):
        parsed = urlparse(response.url)
        raise RuntimeError(
            "El foro redirigió a una dirección distinta del tema oficial. "
            f"Destino final: scheme={parsed.scheme!r}, host={parsed.hostname!r}, "
            f"path={parsed.path!r}, url={response.url!r}"
        )
    response.encoding = response.apparent_encoding or response.encoding
    return response.text


def post_nodes(soup: BeautifulSoup):
    nodes = soup.select("div.post, .post[id^='p'], article.post")
    # Eliminar contenedores duplicados cuando un selector coincide con un descendiente.
    unique = []
    seen = set()
    for node in nodes:
        marker = node.get("id") or str(id(node))
        if marker not in seen:
            seen.add(marker)
            unique.append(node)
    return unique


def post_message(post) -> str:
    candidates = post.select(".postbody .content")
    if not candidates:
        candidates = post.select(".content")
    if not candidates:
        return ""
    # Los selectores pueden anidarse; usar el candidato más profundo.
    node = min(candidates, key=lambda item: len(item.select("*")))
    for unwanted in node.select(".signature, .sig, .postfoot, .edited, .edit, .attach, .attachments"):
        unwanted.decompose()
    return clean(node.get_text(" ", strip=True))


def profile_node(post):
    """Devuelve únicamente el perfil lateral propio de esta publicación."""
    post_id = post.get("id", "")
    if post_id.startswith("p") and post_id[1:].isdigit():
        exact = post.select_one(f"#profile{post_id[1:]}")
        if exact:
            return exact
    return post.select_one(".postprofile")


def user_id_from_href(href: str):
    match = re.search(r"/u(\d+)(?:[/?#]|$)", href or "", re.I)
    return match.group(1) if match else None


def linked_author(post):
    """Extrae el autor desde la cabecera, tolerando variaciones de plantilla."""
    author = post.select_one("p.author")
    if not author:
        return None, None

    # Priorizar enlace de usuario, pero no exigir una URL con formato concreto.
    node = author.select_one("a[href*='/u']") or author.select_one("a")
    if node:
        user_id = user_id_from_href(node.get("href", ""))
        name_node = node.select_one("span.usr_grp_clr strong, span.usr_grp_clr, strong")
        name = clean(name_node.get_text(" ", strip=True) if name_node else node.get_text(" ", strip=True))
        if name and name.casefold() not in {"mensaje", "perfil", "ver perfil"}:
            return user_id, name

    # Respaldo para cabeceras donde el nombre está como texto y no como enlace.
    text = clean(author.get_text(" ", strip=True))
    match = re.search(r"\bpor\s+(.+?)(?:\s+(?:hoy|ayer|el\s+\d)|$)", text, re.I)
    if match:
        name = clean(match.group(1))
        if name:
            return None, name
    return None, None


def profile_author(profile):
    """Lee el nombre del dt del perfil aunque ForoActivo cambie el enlace."""
    if not profile:
        return None, None
    dt = profile.select_one("dt")
    if not dt:
        return None, None

    # El nombre puede estar en un enlace separado del enlace del avatar.
    name_node = dt.select_one("span.usr_grp_clr strong, span.usr_grp_clr")
    if not name_node:
        name_node = dt.select_one("strong a, strong")
    if not name_node:
        links = dt.select("a")
        for link in links:
            value = clean(link.get_text(" ", strip=True))
            if value and not link.select_one("img"):
                name_node = link
                break

    name = clean(name_node.get_text(" ", strip=True)) if name_node else ""
    link = dt.select_one("a[href*='/u']")
    user_id = user_id_from_href(link.get("href", "")) if link else None

    # Si el enlace del avatar solo contiene una imagen, no usar su alt como nombre
    # salvo que el dt no tenga ningún texto identificable.
    if not name:
        image = dt.select_one("a img[alt]")
        name = clean(image.get("alt", "")) if image else ""
    return user_id, name or None


def profile_data_dd(profile):
    """Prioriza el dd que contiene etiquetas de estadísticas y atributos."""
    for dd in profile.select("dd"):
        if dd.select_one("span.label"):
            return dd
    # Respaldo para plantillas sin etiquetas: evitar elegir dd vacíos.
    for dd in profile.select("dd"):
        if dd.select_one("img[alt], img[title]"):
            return dd
    return None


def label_value(dd, aliases):
    """Lee el contenido asociado a una etiqueta explícita de ForoActivo."""
    if not dd:
        return None
    aliases = {alias.casefold() for alias in aliases}
    for label in dd.select("span.label"):
        label_text = clean(label.get_text(" ", strip=True)).strip(" :：").casefold()
        if label_text not in aliases:
            continue
        values = []
        for sibling in label.next_siblings:
            if getattr(sibling, "name", None) == "span" and "label" in (sibling.get("class") or []):
                break
            if getattr(sibling, "name", None) == "br":
                continue
            if getattr(sibling, "name", None) == "img":
                value = clean(sibling.get("alt") or sibling.get("title") or "")
                if value:
                    return value
                continue
            if isinstance(sibling, str):
                value = clean(str(sibling)).strip(" :：")
                if value:
                    values.append(value)
        value = clean(" ".join(values)).strip(" :：")
        if value:
            # Las etiquetas numéricas deben devolver solo su valor inmediato.
            return value.split()[0] if aliases & {"mensajes", "posts", "publicaciones", "monedas", "moneda", "coins"} else value
    return None


def first_unlabeled_attribute_image(dd):
    """En el diseño actual de Legacy, la raza es el primer icono del dd."""
    if not dd:
        return None
    for child in dd.children:
        if getattr(child, "name", None) == "span" and "label" in (child.get("class") or []):
            label_text = clean(child.get_text(" ", strip=True)).strip(" :：")
            if label_text:
                break
        if getattr(child, "name", None) == "img":
            value = clean(child.get("alt") or child.get("title") or "")
            if value and value.casefold() not in {"rango a", "rango b", "rango c"}:
                return value
    return None


def as_number(value):
    if value is None:
        return None
    digits = re.sub(r"[^\d]", "", str(value))
    return int(digits) if digits else None


def extract_user(post):
    profile = profile_node(post)
    if not profile:
        return None

    header_id, header_name = linked_author(post)
    profile_id, profile_name = profile_author(profile)

    # No mezclar datos si el encabezado y el perfil pertenecen a usuarios distintos.
    if header_id and profile_id and header_id != profile_id:
        print(
            f"Aviso: ID de autor no coincide con el perfil "
            f"(encabezado={header_id}, perfil={profile_id}, post_id={post.get('id')!r}); "
            "se descartan los datos del perfil para no atribuir estadísticas a otra persona.",
            file=sys.stderr,
        )
        profile = None
        profile_id, profile_name = None, None

    user_id = header_id or profile_id
    name = header_name or profile_name
    if not name:
        print(
            f"Aviso: no se pudo leer el nombre del autor ni del perfil "
            f"(post_id={post.get('id')!r}, cabecera={header_name!r}, perfil={profile_name!r}).",
            file=sys.stderr,
        )
        return None
    if header_name and profile_name and header_name.casefold() != profile_name.casefold():
        print(
            f"Aviso: nombre de encabezado y perfil no coincide "
            f"({header_name!r} / {profile_name!r}, post_id={post.get('id')!r}); "
            "se conserva el nombre del encabezado.",
            file=sys.stderr,
        )

    dd = profile_data_dd(profile)
    race = first_unlabeled_attribute_image(dd)
    character_class = label_value(dd, LABELS["clase"])
    sex = label_value(dd, LABELS["sexo"])
    messages = label_value(dd, LABELS["mensajes"])
    coins = label_value(dd, LABELS["monedas"])

    return {
        "id_foro": user_id,
        "nombre": name,
        "raza": race,
        "clase": character_class,
        "sexo": sex,
        "mensajes": as_number(messages),
        "monedas": as_number(coins),
    }


def next_topic_pages(soup: BeautifulSoup, current_url: str):
    pages = set()
    for link in soup.select("a[href]"):
        href = urljoin(current_url, link.get("href", ""))
        if not allowed_topic_url(href):
            continue
        query = parse_qs(urlparse(href).query)
        if "start" in query:
            try:
                start = int(query["start"][0])
            except (ValueError, IndexError):
                continue
            if start >= 0:
                pages.add(start)
    return sorted(pages)


def load_existing():
    try:
        with open(OUTPUT, "r", encoding="utf-8") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError):
        return {}


def main():
    session = requests.Session()
    pending = [TOPIC_URL]
    visited = set()
    users = {}
    posts_read = 0

    while pending and len(visited) < MAX_PAGES:
        url = pending.pop(0)
        parsed = urlparse(url)
        start_values = parse_qs(parsed.query).get("start", ["0"])
        start = start_values[0]
        if start in visited:
            continue
        visited.add(start)

        print(f"Leyendo página del tema oficial (start={start})…")
        html = fetch_page(session, url)
        soup = BeautifulSoup(html, "html.parser")

        posts = post_nodes(soup)
        print(f"  Contenedores de publicaciones encontrados: {len(posts)}")
        for post in posts:
            posts_read += 1
            message = post_message(post)
            if not re.fullmatch(r"presente\.?", message, flags=re.IGNORECASE):
                continue
            user = extract_user(post)
            if not user:
                profile = profile_node(post)
                print(
                    "Aviso: «Presente» detectado, pero no se pudo extraer el perfil "
                    f"(perfil={'sí' if profile else 'no'}, post_id={post.get('id')!r}); se omite.",
                    file=sys.stderr,
                )
                continue
            # Si hay más de una inscripción del mismo usuario, prevalece la última leída.
            users[user.get("id_foro") or user["nombre"].casefold()] = user
            print(f"  Inscripción detectada: {user['nombre']}")

        for next_start in next_topic_pages(soup, url):
            if str(next_start) not in visited:
                next_url = f"{TOPIC_URL}?start={next_start}"
                if next_url not in pending:
                    pending.append(next_url)
        time.sleep(0.4)

    if not users:
        raise RuntimeError(
            "No se detectaron inscripciones válidas. Se conserva usuarios.json para evitar publicar una lista vacía. "
            "Comprueba si ForoActivo cambió el HTML del tema."
        )

    existing = load_existing()
    result = {
        "actualizado": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tema": TOPIC_URL,
        "paginas_consultadas": len(visited),
        "publicaciones_leidas": posts_read,
        "total_usuarios": len(users),
        "nota": "Inscripciones detectadas en el tema oficial. Se aceptan únicamente mensajes cuyo contenido completo sea «Presente» o «Presente.» (sin distinguir mayúsculas).",
        "usuarios": sorted(users.values(), key=lambda item: item["nombre"].casefold()),
    }

    with open(OUTPUT, "w", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
        file.write("\n")

    print(f"Lista actualizada: {len(users)} usuario(s), {len(visited)} página(s), {posts_read} publicación(es).")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
