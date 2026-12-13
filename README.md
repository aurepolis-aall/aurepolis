# Academia Legacy — Lista de Usuarios

Página pública de la **Lista de Usuarios** de Academia Legacy.

## Archivos

- `index.html`: interfaz web con buscador, ordenamiento y acceso a la actualización manual.
- `usuarios.json`: datos que consume la página.
- `actualizar.py`: lee exclusivamente el tema oficial de usuarios, detecta publicaciones cuyo contenido completo sea `Presente` o `Presente.` y extrae el perfil del autor.
- `requirements.txt`: dependencias Python.
- `.github/workflows/actualizacion.yml`: ejecución diaria y manual mediante GitHub Actions.

## Publicación con GitHub Pages

Configurar **Settings → Pages → Deploy from a branch → main → /(root)**.

Sitio: https://aurepolis-aall.github.io/aurepolis/

## Actualización

- Automática: todos los días a las 23:00, hora de Chile (`America/Santiago`).
- Manual: botón **ACTUALIZAR AHORA** de la página; abre el flujo de GitHub Actions.
- La ejecución manual solo continúa si quien la inicia es `aurepolis-aall`. GitHub exige iniciar sesión y permisos de escritura en el repositorio.
- El flujo conserva `usuarios.json` si no encuentra inscripciones válidas, para no publicar accidentalmente una lista vacía.

## Fuente única

https://academialegacy.activoforo.com/t5482-lista-oficial-de-usuarios

El extractor rechaza redirecciones y URLs que no pertenezcan al tema oficial. No usa búsquedas globales del foro ni credenciales de usuario.
