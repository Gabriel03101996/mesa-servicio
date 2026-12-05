# Librerías de terceros (static/vendor)

Todas se sirven desde este directorio; ninguna página carga recursos desde un CDN
(especificación 7.1). Los archivos son copias sin modificar de la carpeta `dist/` del
paquete publicado en npm (en Bootstrap Icons, de `font/`).

| Archivo | Paquete y versión | Origen (tarball de npm) | Licencia | SHA-384 |
| --- | --- | --- | --- | --- |
| `bootstrap/bootstrap.min.css` | bootstrap 5.3.9 (`dist/css/bootstrap.min.css`) | https://registry.npmjs.org/bootstrap/-/bootstrap-5.3.9.tgz | MIT | `sha384-yEPZ7jP9S0QKiUQ0m3jjsO4ProIW7wvR9gXkI7JOGa2XVsw53Yke2bsdkBbjmmiX` |
| `bootstrap/bootstrap.bundle.min.js` | bootstrap 5.3.9 (`dist/js/bootstrap.bundle.min.js`, incluye Popper) | https://registry.npmjs.org/bootstrap/-/bootstrap-5.3.9.tgz | MIT | `sha384-WyOxWvTyr1QaMPfiPJSv76iReVthorl5uWlFtZPyK0IEB0hGzo9y5Bp9mYanr8Bu` |
| `htmx/htmx.min.js` | htmx.org 2.0.11 (`dist/htmx.min.js`) | https://registry.npmjs.org/htmx.org/-/htmx.org-2.0.11.tgz | 0BSD | `sha384-2OatzQy1H+Zd/IIrjr1TcuDGqLXeHhbooAyJY1KdQMKnr4LZ22k31GBLdYKHmVjg` |
| `alpinejs/alpine-csp.min.js` | @alpinejs/csp 3.17.6 (`dist/cdn.min.js`) | https://registry.npmjs.org/@alpinejs/csp/-/csp-3.17.6.tgz | MIT | `sha384-ZhqDvbMi8/X+HL8i7aCYebHXgRRPShaPu/q79YlMyhkNawHdYdgmdAiASCiEVaZ8` |
| `bootstrap-icons/bootstrap-icons.min.css` | bootstrap-icons 1.13.2 (`font/bootstrap-icons.min.css`) | https://registry.npmjs.org/bootstrap-icons/-/bootstrap-icons-1.13.2.tgz | MIT | `sha384-nWN3KqaaVcbEsCjLSV+2jMjh62Iny/+mN3srM8TZeM8N6aj7eDl5wwYggjAJ4/sJ` |
| `bootstrap-icons/fonts/bootstrap-icons.woff2` | bootstrap-icons 1.13.2 (`font/fonts/bootstrap-icons.woff2`) | https://registry.npmjs.org/bootstrap-icons/-/bootstrap-icons-1.13.2.tgz | MIT | `sha384-3244+MXg/RYJtpyex6rHizzzKnMvpfOn/NclFlkM8AIgKtYHT8CLQEJx6xyDFEpr` |
| `bootstrap-icons/fonts/bootstrap-icons.woff` | bootstrap-icons 1.13.2 (`font/fonts/bootstrap-icons.woff`) | https://registry.npmjs.org/bootstrap-icons/-/bootstrap-icons-1.13.2.tgz | MIT | `sha384-djaUP7PFk2XOEMATfi4TSaFL2X2190OquAlsbym0RbgKyPKjHvXKFm72Jfno/5VC` |

## Notas

- Alpine.js usa la compilación CSP: no evalúa expresiones con `new Function()`, así que no
  exige `'unsafe-eval'` cuando se active django-csp. Los componentes se registran con
  `Alpine.data()` en `static/js/app.js`; en las plantillas solo van nombres de propiedades y
  métodos (`x-data="sidebar"`, `@click="toggle"`).
- Los archivos de Bootstrap terminan con un comentario `sourceMappingURL` hacia un `.map`
  que no se incluye. Solo provoca un 404 en las herramientas de desarrollo del navegador.
  Si se adopta `ManifestStaticFilesStorage`, habrá que añadir los `.map` o quitar esa línea.
- Bootstrap Icons se usa como fuente web: `<i class="bi bi-<nombre>" aria-hidden="true"></i>`.
  El CSS carga `fonts/bootstrap-icons.woff2?<hash>` con ruta relativa, así que la carpeta
  `fonts/` debe quedar junto a `bootstrap-icons.min.css`. Integridad del tarball 1.13.2
  verificada contra `dist.integrity` (`sha512-fAU1Ly3dH7hwRg+CB8EZ0Vl0fF80zgXHeUVJyfUOKzoURr+TbwISbCW5tKUoQLERaWYG2emTCybcPbD96hdD1A==`).

## Cómo actualizar

1. Consultar la versión: `curl -s https://registry.npmjs.org/<paquete> | jq '."dist-tags"'`.
2. Descargar el tarball en un directorio vacío y comprobar su integridad contra
   `dist.integrity` de `https://registry.npmjs.org/<paquete>/<versión>`.
3. Copiar solo los archivos minificados listados arriba, con el mismo nombre de destino.
4. Recalcular el hash: `openssl dgst -sha384 -binary <archivo> | base64`.
5. Actualizar esta tabla y ejecutar las pruebas FND-06.
