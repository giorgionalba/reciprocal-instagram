# Handoff de diseño — Recíproco

Para el agente que implemente la UI. Spec funcional: `docs/plans/2026-12-04-unfollow-tool-design.md`.

## Archivos
- `Main.dc.html`: pantalla principal (lista de quién no te sigue).
- `Conectar.dc.html`: primer uso (conectar Instagram + subir export).

Son archivos de **referencia visual**, no código para copiar. Usan un formato propio de Claude Design
(`<x-dc>`, `<sc-for>`, `<sc-if>`, `{{ holes }}`, `class Component extends DCLogic`).
Traducí la estructura y los estilos inline al stack del proyecto. No copies ese runtime.

## Tokens

| Token | Valor | Uso |
|---|---|---|
| `bg` | `#FAFAFA` | fondo de página |
| `surface` | `#FFFFFF` | tarjetas, header, lista |
| `border` | `#DBDBDB` | bordes de tarjetas y header |
| `divider` | `#EFEFEF` | separadores entre filas, botón secundario, track de la barra |
| `text` | `#262626` | texto principal |
| `text-muted` | `#737373` | texto secundario (4.7:1 sobre blanco) |
| `text-body` | `#525252` | párrafos en tarjetas |
| `primary` | `#0068D6` (hover `#004FA3`) | botón "Dejar de seguir", links. Más oscuro que el azul de IG para pasar 4.5:1 con texto blanco |
| `success` | `#1A7A35` / dot `#1A8A3A` / fondo `#EEF7F0` | "Hecho", conectado |
| `error` | `#B3261E` | texto de error en fila |
| `queued-text` | `#A3195B` | "En cola", "Dejando de seguir…" |
| `warning` | fondo `#FFF4E5`, borde `#F5C98B`, texto `#5C3300`, icono `#8A4B00` | aviso de bloqueo |
| `ring-gradient` | `conic-gradient(from 210deg, #FEDA75, #FA7E1E, #D62976, #962FBF, #4F5BD5, #FEDA75)` | logo y anillo de avatar en cola |
| `bar-gradient` | `linear-gradient(90deg, #FA7E1E, #D62976, #962FBF)` | barra de progreso diario |

**Tipografía:** Figtree (Google Fonts), pesos 400/500/600/700/800.
- H1: 40px / 800 / line-height 1.08 / letter-spacing -0.03em
- H2: 20px / 700
- Body: 15–16px / line-height 1.5
- Meta: 13–14px

**Radios:** tarjetas 14px · botones 8px (CTA grande 10px) · inputs 8px · avatares 50%.
**Espaciado:** contenedor `max-width: 1040px`, padding lateral 24px, gap entre bloques 24px, padding de tarjeta 28px.
**Touch targets:** todos los botones tienen `min-height: 40px` (CTA 48px).

## Regla de diseño principal
El degradé de Instagram aparece **solo** en tres lugares: el logo, el anillo de los avatares
en cola o procesando, y la barra de progreso del día. Que no se use como decoración en otros lados.

## Pantalla: Lista (`Main.dc.html`)
1. **Header:** logo (anillo con degradé + "Recíproco"), "Conectado como @usuario" con dot verde, origen y fecha de los datos ("Datos del 2 dic 2026" o "Escaneado el 4 dic, 14:30") y dos acciones de texto: "Subir export" y "Escanear desde Instagram".
2. **Aviso de bloqueo** (solo si el worker se frenó): banner naranja con `role="alert"`.
   **Escaneo en curso** (nuevo, no está dibujado en el `.dc.html`): mismo lugar que el aviso, en tarjeta blanca con borde `border`. Texto "Leyendo seguidos: 420 de 1.204", barra de progreso con `bar-gradient`, botón "Cancelar escaneo" (outline). Usa `aria-live="polite"` y mientras dura muestra "Cola en pausa mientras escaneamos".
3. **Resumen:** H1 "{N} cuentas no te siguen de vuelta", subtítulo con el total de seguidos.
   A la derecha: "Hoy X dejadas de seguir" (con límite diario configurado: "Hoy X de N por día" y barra con degradé), "{n} en cola · la próxima en {s} s" y botón Pausar/Reanudar.
   Al llegar al límite, esa línea pasa a "Límite de hoy alcanzado. Seguimos mañana con {n} en cola".
   Tocar "Dejar de seguir" cambia la fila a "En cola" **al instante** (respuesta optimista de HTMX), sin esperar al worker.
4. **Pestañas:** No te siguen · La sigo igual ({n}) · Historial. La activa tiene subrayado negro de 2px. Buscador a la derecha.
5. **Lista:** fila = avatar 48px + username (link al perfil) + subtítulo + acciones.

| Estado | Anillo | Subtítulo | Acciones |
|---|---|---|---|
| pendiente | gris `#DBDBDB` | "La seguís desde {mes año}" (muted) | "La sigo igual" (secundario) + "Dejar de seguir" (primario) |
| en cola | degradé, quieto | "En cola" (`queued-text`) | "Cancelar" (outline) |
| procesando | degradé **girando** (1.4s; sin animación con `prefers-reduced-motion`) | "Dejando de seguir…" | — |
| hecho | gris, avatar y nombre al 45% de opacidad | "Ya no la seguís" | "✓ Hecho" en verde |
| error | gris | "No se pudo: {motivo}" (`error`) | "Quitar de la lista" |

6. **Pie:** nota sobre privacidad y por qué va despacio.

## Pantalla: Primer uso (`Conectar.dc.html`)
- H1 "Descubrí quién no te sigue de vuelta" + subtítulo de privacidad.
- Dos tarjetas en grid (`auto-fit, minmax(320px, 1fr)`):
  1. **Conectá tu Instagram:** al completarse, el número pasa a check verde y aparece "Conectado como @usuario · Cambiar cuenta".
  2. **Subí tus datos de Instagram:** pasos para pedir el export (Centro de cuentas → Tu información y permisos → Descargar tu información → Seguidores y seguidos, JSON) + dropzone que acepta `.zip` o los `.json` sueltos.
  Debajo de la dropzone (nuevo, no está dibujado en el `.dc.html`): separador "o, si no querés esperar el export" y botón secundario **"Escanear desde Instagram"**, con la línea "Más lento en cuentas grandes. Usa tu sesión, sin contraseña". Al tocarlo, la tarjeta muestra el mismo bloque de progreso que en la pantalla principal.
- CTA "Ver quién no me sigue", deshabilitado hasta que haya datos (export subido o escaneo completo).

## Accesibilidad
- Botones y links reales, no divs con onClick.
- Focus visible: outline 2px `#0068D6`, offset 2px.
- Iconos decorativos con `aria-hidden`, label oculto en el buscador.
- Responsive: todo hace wrap y la lista sigue usable a 390px de ancho.
