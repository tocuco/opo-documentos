# Canal de actualizaciones de Agent Penitenciari

Publica gratis en internet los textos que la app descarga para mantenerse al día.

## Ponerlo en marcha (una sola vez)

1. Crea una cuenta en https://github.com y un repositorio **público** llamado `opo-documentos`.
2. Ejecuta `python tools/preparar-canal.py` en la carpeta de la app: crea la carpeta `opo-documentos` al lado.
3. Sube todo su contenido al repositorio.
4. En el repositorio: Settings → Pages → Source: **GitHub Actions**.
5. Actions → «Actualizar documentos» → Run workflow.
6. La dirección del canal es `https://TU_USUARIO.github.io/opo-documentos/`. Ponla en `CANAL` de `project/Main.dc.html`
   y compila la app (`npm run apk` dentro de `app/`).

A partir de ahí se ejecuta solo cada día. Si una ejecución falla, GitHub te avisa por correo.

## Qué se actualiza solo

- Cambios en el texto de las normas de `tools/catalogo.json`.
- Circulares e instrucciones nuevas publicadas en los listados de Justícia.
- La traducción automática de lo que solo se publica en un idioma.

## Qué hay que añadir a mano

- Una **norma nueva**: añadirla a `leyes` en `tools/catalogo.json` con su `eli`, su `boe` y una `ficha`:
  `{"id":"x","abbr":"X","name":"Nombre","ref":"Ley 1/2027","url":"https://…","scope":"cat"}`
- Las preguntas de test no se generan solas.
- Conviene revisar de vez en cuando las traducciones automáticas y los textos escaneados.
