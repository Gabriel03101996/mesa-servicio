# Librerías de terceros para las pruebas e2e (tests/e2e/vendor)

Solo las usan las pruebas extremo a extremo (`pytest -m e2e tests/e2e`). No forman parte de
los estáticos de la aplicación ni de la imagen de producción. El archivo es una copia sin
modificar del paquete publicado en npm.

| Archivo | Paquete y versión | Origen (tarball de npm) | Licencia | SHA-384 |
| --- | --- | --- | --- | --- |
| `axe.min.js` | axe-core 4.14.1 (`axe.min.js`) | https://registry.npmjs.org/axe-core/-/axe-core-4.14.1.tgz | MPL-2.0 | `sha384-xt1SFg49QaDwsyt0Xfs2XAyBtYPClXl3X2q5OOLeGAUmq9jZTYIMdztpF99WdhiH` |

Integridad del tarball verificada contra `dist.integrity`:
`sha512-FHfa+lmNjQZfJz1q8wKqIDwC6DExcHt/pkjNQb09a3NPjCKg2rhu5qb2S4r76ASyFNNtuFooJpZe37OgudVGtQ==`.

## Uso

`tests/e2e/conftest.py` inyecta el archivo en la página con Playwright
(`page.add_script_tag(path=...)`) y ejecuta `axe.run` con las reglas WCAG 2.1 A y AA
(RNF-09). Las pruebas fallan con violaciones de impacto `serious` o `critical`.

## Cómo actualizar

Se sigue el mismo procedimiento que en `static/vendor/README.md`: consultar la versión,
verificar `dist.integrity`, copiar `axe.min.js`, recalcular el SHA-384, actualizar esta
tabla y ejecutar `pytest -m e2e tests/e2e --no-cov`.
