# Librerías de terceros (static/vendor)

Todas se sirven desde este directorio; ninguna página carga recursos desde un CDN
(especificación 7.1). Los archivos son copias sin modificar de la carpeta `dist/` del
paquete publicado en npm.

| Archivo | Paquete y versión | Origen (tarball de npm) | Licencia | SHA-384 |
| --- | --- | --- | --- | --- |
| `bootstrap/bootstrap.min.css` | bootstrap 5.3.9 (`dist/css/bootstrap.min.css`) | https://registry.npmjs.org/bootstrap/-/bootstrap-5.3.9.tgz | MIT | `sha384-yEPZ7jP9S0QKiUQ0m3jjsO4ProIW7wvR9gXkI7JOGa2XVsw53Yke2bsdkBbjmmiX` |
| `bootstrap/bootstrap.bundle.min.js` | bootstrap 5.3.9 (`dist/js/bootstrap.bundle.min.js`, incluye Popper) | https://registry.npmjs.org/bootstrap/-/bootstrap-5.3.9.tgz | MIT | `sha384-WyOxWvTyr1QaMPfiPJSv76iReVthorl5uWlFtZPyK0IEB0hGzo9y5Bp9mYanr8Bu` |
| `htmx/htmx.min.js` | htmx.org 2.0.11 (`dist/htmx.min.js`) | https://registry.npmjs.org/htmx.org/-/htmx.org-2.0.11.tgz | 0BSD | `sha384-2OatzQy1H+Zd/IIrjr1TcuDGqLXeHhbooAyJY1KdQMKnr4LZ22k31GBLdYKHmVjg` |
| `alpinejs/alpine-csp.min.js` | @alpinejs/csp 3.17.6 (`dist/cdn.min.js`) | https://registry.npmjs.org/@alpinejs/csp/-/csp-3.17.6.tgz | MIT | `sha384-ZhqDvbMi8/X+HL8i7aCYebHXgRRPShaPu/q79YlMyhkNawHdYdgmdAiASCiEVaZ8` |

## Notas

- Alpine.js usa la compilación CSP: no evalúa expresiones con `new Function()`, así que no
  exige `'unsafe-eval'` cuando se active django-csp. Los componentes se registran con
  `Alpine.data()` en `static/js/app.js`; en las plantillas solo van nombres de propiedades y
  métodos (`x-data="sidebar"`, `@click="toggle"`).
- Los archivos de Bootstrap terminan con un comentario `sourceMappingURL` hacia un `.map`
  que no se incluye. Solo provoca un 404 en las herramientas de desarrollo del navegador.
  Si se adopta `ManifestStaticFilesStorage`, habrá que añadir los `.map` o quitar esa línea.

## Cómo actualizar

1. Consultar la versión: `curl -s https://registry.npmjs.org/<paquete> | jq '."dist-tags"'`.
2. Descargar el tarball en un directorio vacío y comprobar su integridad contra
   `dist.integrity` de `https://registry.npmjs.org/<paquete>/<versión>`.
3. Copiar solo los archivos minificados listados arriba, con el mismo nombre de destino.
4. Recalcular el hash: `openssl dgst -sha384 -binary <archivo> | base64`.
5. Actualizar esta tabla y ejecutar las pruebas FND-06.
