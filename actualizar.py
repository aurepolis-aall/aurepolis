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
    candidates = post.select(".postbody .content, .postbody .entry-content, .postbody .post-entry, .postbody")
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
    # En ForoActivo/phpBB3 el perfil del autor suele ser un elemento dl.
    return post.select_one(
        "dl.postprofile, .postprofile, .post_profile, "
        ".post-author, .author, .postprofile dl"
    )


def author_name(post, profile) -> str:
    # Primero buscar el enlace de perfil de usuario dentro del post.
    for scope in (profile, post):
        for node in scope.select("a[href*='/u'], a[href*='profile?mode=viewprofile'], a[href*='memberlist']"):
            value = clean(node.get_text(" ", strip=True))
            if value and value.casefold() not in {"perfil", "ver perfil"}:
                return value

    # En el tema de Legacy el nombre aparece como texto del bloque de perfil,
    # seguido por las imágenes de raza/clase/sexo y los contadores.
    labels = ("raza", "clase", "sexo", "género", "genero", "mensajes", "monedas")
    for value in profile.stripped_strings:
        candidate = clean(value).strip(" :：-")
        if not candidate:
            continue
        if any(candidate.casefold().startswith(label) for label in labels):
            break
        if candidate.casefold() not in {"online", "offline", "conectado", "desconectado"}:
            return candidate

    # Último recurso: autor indicado en la cabecera del mensaje.
    for node in post.select(".author a, .post-author a, .posthead a, .post-header a"):
        value = clean(node.get_text(" ", strip=True))
        if value:
            return value
    return ""


def extract_labeled_value(profile_text: str, aliases: tuple[str, ...]):
    all_aliases = sorted(
        {alias for group in LABELS.values() for alias in group},
        key=len,
        reverse=True,
    )
    next_label = "|".join(re.escape(alias) for alias in all_aliases)
    for alias in aliases:
        pattern = (
            rf"\b{re.escape(alias)}\s*[:：]\s*"
            rf"(.*?)(?=\s+(?:{next_label})\s*[:：]|$)"
        )
        match = re.search(pattern, profile_text)
        if match:
            value = clean(match.group(1))
            if value:
                return value
    return None


def as_number(value):
    if value is None:
        return None
    digits = re.sub(r"[^\d]", "", value)
    return int(digits) if digits else None


def extract_user(post):
    profile = profile_node(post)
    if not profile:
        return None

    name = author_name(post, profile)
    if not name:
        return None

    profile_text = clean(profile.get_text(" ", strip=True))
    image_values = []
    for image in profile.select("img[alt], img[title]"):
        value = clean(image.get("alt") or image.get("title") or "")
        if value and value.casefold() != name.casefold() and value.casefold() not in {"online", "offline"}:
            if value not in image_values:
                image_values.append(value)

    race = extract_labeled_value(profile_text, LABELS["raza"])
    character_class = extract_labeled_value(profile_text, LABELS["clase"])
    sex = extract_labeled_value(profile_text, LABELS["sexo"])

    # Los iconos de atributos del perfil aparecen como imágenes:
    # raza, clase y sexo. Los atributos alt/title contienen sus nombres.
    if race is None and len(image_values) >= 1:
        race = image_values[0]
    if character_class is None and len(image_values) >= 2:
        character_class = image_values[1]
    if sex is None and len(image_values) >= 3:
        sex = image_values[2]

    messages_match = re.search(r"\b(?:mensajes|posts|publicaciones)\s*[:：]\s*([\d.,]+)", profile_text, re.I)
    coins_match = re.search(r"\b(?:monedas|moneda|coins)\s*[:：]\s*([\d.,]+)", profile_text, re.I)

    return {
        "nombre": name,
        "raza": race,
        "clase": character_class,
        "sexo": sex,
        "mensajes": as_number(messages_match.group(1)) if messages_match else None,
        "monedas": as_number(coins_match.group(1)) if coins_match else None,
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
            users[user["nombre"].casefold()] = user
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
