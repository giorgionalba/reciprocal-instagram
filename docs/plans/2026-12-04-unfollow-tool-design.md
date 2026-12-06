# Spec: herramienta local para dejar de seguir a quien no te sigue en Instagram

Fecha: 2026-12-04 · Estado: **aprobada**

## 1. Qué es y para qué

Una app que corre **en tu compu**. Te muestra la lista de cuentas que seguís y que no te siguen.
Al lado de cada una hay un botón **"Dejar de seguir"**. Lo tocás y el programa, por detrás, abre ese perfil
en un navegador real con tu sesión y deja de seguirlo, sin que tengas que hacer nada más.

**Por qué:** hacerlo a mano es tedioso (buscar cada perfil, entrar, tocar dos botones). Las apps que ya existen
piden tu contraseña y suelen ser inseguras o hacer que Instagram te bloquee.

**Éxito =** cargás tus datos, ves la lista en segundos y vas tocando "Dejar de seguir". Las cuentas
desaparecen de Instagram de verdad, sin bloqueos y sin haber dado tu contraseña a nadie.

## 2. Objetivos, no-objetivos y anti-objetivos

**Objetivos**
- Ver la lista de "no me siguen de vuelta", con búsqueda.
- Armar esa lista desde el export oficial **o** escaneando tu perfil desde el navegador, sin esperar el export.
- Dejar de seguir con un clic: la acción la ejecuta el programa en segundo plano.
- Poder tocar "Dejar de seguir" en varias cuentas seguidas sin esperar: la app encola y maneja los tiempos.
- Marcar cuentas como "La sigo igual" para que no vuelvan a aparecer en la lista.
- Ver el estado de cada cuenta (en cola, hecho, error) y el progreso del día.

**No-objetivos (v1)**
- Filtro por tipo de contenido (tech, etc.). Se descartó.
- Botón que deje de seguir a todos sin revisión. "Encolar todas" existe, pero deja la cola en pausa para que canceles las que quieras conservar antes de reanudar.
- Deploy en la nube, varios usuarios, app de celular.
- Seguir cuentas, analizar métricas o cualquier otra acción en Instagram.

**Anti-objetivos (aunque funcione, esto sería un fracaso)**
- Que Instagram bloquee o restrinja la cuenta.
- Que el programa pida, guarde o envíe tu contraseña.
- Que dejes de seguir a alguien que no elegiste.

## 3. Decisiones tomadas
- **Enfoque:** opción 1, Python + Playwright, corriendo local. (Recomendada y aceptada al pedir el plan.)
- **Unfollow automático por detrás:** pediste que con un botón se haga todo solo.
- **Sin filtro de contenido:** "el extra no importa".
- **Herramienta de desarrollo:** se programa con T3 Code (la app para programar con agentes). No cambia el stack.
- **Base de datos: SQLite** (comparado con PostgreSQL). App local de un solo usuario: SQLite es un archivo, no necesita servidor ni Docker y alcanza de sobra para este volumen.
- **Límites:** **sin pausa** entre unfollows y **sin límite por día** (configurables).
- **Nombre:** la app se llama **Recíproco** en la UI. El repo y el paquete de Python se llaman `reciprocal`.
- **Repo público en GitHub:** `reciprocal-instagram`.
- **Idioma y convenciones:** todo el código (identificadores, comentarios, docstrings), los mensajes de commit y los PRs van en **inglés**. Los commits siguen **Conventional Commits** (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`). Los textos de la UI quedan en **español rioplatense**, como en el diseño.
- **De dónde sale la lista, dos fuentes en la v1:**
  - **Principal: el export oficial de tus datos** de Instagram (JSON). Es legal y no hace falta automatizar nada para leerlo. Contra: tarda en llegar y queda desactualizado.
  - **Plan B: escaneo desde el navegador** (sección 6.2). Lee tus listas de seguidores y seguidos en el momento, con la misma sesión. Contra: es lento en cuentas grandes y es más automatización.
- **Cola sin demora para vos:** tocás "Dejar de seguir" en todas las que quieras, cada una pasa al instante a "En cola" y la app controla los tiempos entre unfollows.
- **Navegador:** Playwright con **perfil persistente** en una carpeta local y ventana **visible**. Iniciás sesión vos una vez; con la ventana visible se nota menos como bot y ves lo que pasa.

## 4. Decisiones técnicas (propuestas por Claude y aceptadas)

| Tema | Decisión | Por qué |
|---|---|---|
| Lenguaje y versión | Python 3.12, dependencias con `uv` | Moderno y simple. |
| Backend | FastAPI | Liviano, async y bueno para portfolio. |
| Frontend | HTML + HTMX servido por FastAPI (sin React) | Una sola tecnología, sin build. Alcanza para una lista con botones. |

**Propuestas de Claude para el escaneo (sección 6.2), se pueden ajustar:**

| Tema | Decisión | Por qué |
|---|---|---|
| Cómo se leen las listas | Escuchando las respuestas JSON que la web de Instagram ya pide mientras se scrollea; el DOM solo como respaldo | Los datos llegan completos y estructurados, y se rompe menos que leer el HTML. No se llama a ningún endpoint por fuera de lo que hace la propia página. |
| Ritmo | Pausa aleatoria de **2 a 5 s** entre scrolls | Parecido a una persona scrolleando, para no activar límites. |
| Frecuencia | Máximo **2 escaneos por día** | Cada escaneo de una cuenta grande son cientos de cargas. |
| Convivencia con la cola | Mientras escanea, la cola se pausa y se reanuda sola al terminar | Usan el mismo navegador y no deben pisarse. |

## 5. Cómo se usa

1. Corrés `uv run app` y se abre `http://localhost:8000`.
2. **Primera vez:** botón "Conectar Instagram". Se abre una ventana de Chromium en instagram.com, iniciás sesión vos y la sesión queda guardada en `./browser-profile/`.
3. Cargás la lista por uno de los dos caminos:
   - **Export:** en Instagram, Centro de cuentas → Tu información y permisos → *Descargar tu información* → solo "Seguidores y seguidos", **formato JSON**, desde el principio. Cuando llega, subís el zip (o los JSON).
   - **Escanear ahora:** botón "Escanear desde Instagram". La app recorre tus seguidores y seguidos en el navegador y muestra el progreso.
4. Aparece la lista de quién no te sigue.
5. Tocás **"Dejar de seguir"** en todas las que quieras, sin esperar entre una y otra. Cada una pasa al instante a "En cola" y un worker las procesa de a una, con pausas.
6. Cada fila cambia de estado (en cola → procesando → hecho ✓ o error ✗) sin recargar la página.

## 6. Funcionalidades

### 6.1 Importar el export
- Acepta el `.zip` completo o los archivos sueltos `followers_1.json` (puede haber `followers_2.json`, etc.) y `following.json`.
- El parser tolera las variantes de formato que usó Instagram en distintas épocas (usuario en `string_list_data[].value` o en `title`).
- Calcula `no_me_siguen = seguidos − seguidores`, comparando usernames en minúsculas.
- Guarda la fecha del export y la muestra ("Datos del 02/12/2026").
- Reimportar un export nuevo actualiza la lista sin perder la lista de "la sigo igual" ni el historial.

### 6.2 Escanear desde Instagram (plan B)
- Botón **"Escanear desde Instagram"**, en el primer uso y junto a "Actualizar datos" en la pantalla principal.
- Con la sesión guardada, abre tu perfil, abre el diálogo de **Seguidos**, lo scrollea hasta el final y después hace lo mismo con **Seguidores**.
- Junta los usernames escuchando las respuestas JSON que la propia página recibe al scrollear. Si no las encuentra, lee el DOM como respaldo.
- Muestra el progreso en vivo: "Leyendo seguidos: 420 de 1.204". El total sale del contador de tu perfil.
- Se puede **cancelar**. Un escaneo incompleto **no** reemplaza la lista, porque con datos parciales aparecerían cuentas que sí te siguen.
- Al terminar, actualiza la lista igual que un export nuevo: conserva "la sigo igual" y el historial, y la marca como "Escaneado el 04/12/2026 14:30".
- Los escaneos de seguidos no traen "desde cuándo lo seguís". Si hay un export previo, se conserva esa fecha; si no, se muestra vacía.
- Usa los mismos frenos de seguridad que el worker (6.4) y el ritmo y los límites de la sección 4.

### 6.3 La lista
- Columnas: username (con link al perfil), desde cuándo lo seguís (timestamp del export), estado y acciones.
- Búsqueda por username y orden por fecha o por nombre.
- Acciones por fila:
  - **Dejar de seguir:** pasa a la cola.
  - **La sigo igual:** sale de la lista. Se puede ver y deshacer desde una pestaña aparte.
  - **Cancelar:** solo mientras está en cola.
- Arriba: contador "X no te siguen · Y dejadas de seguir hoy · Z en cola" y un botón **Pausar / Reanudar**.

### 6.4 La cola y el worker (el que hace el trabajo por detrás)
**Cómo se comporta la cola:**
- Tocar "Dejar de seguir" **responde al instante**: la cuenta pasa a "En cola" sin esperar a Instagram. Podés encolar todas las que quieras seguidas.
- El worker procesa de a una, en el orden en que las encolaste.
- La cola **se guarda en SQLite**. Si cerrás la app, al abrirla sigue donde quedó.
- Al llegar al límite diario, lo que queda en cola **espera al día siguiente** y no se pierde. La UI lo dice: "Límite de hoy alcanzado. Seguimos mañana con 12 en cola".
- La app tiene que estar abierta para que la cola avance.

Por cada cuenta en la cola:
1. Abre `https://www.instagram.com/<username>/`.
2. Busca el botón del estado de seguimiento ("Siguiendo" / "Following").
   - Si ya dice "Seguir" / "Follow": la marca **ya no la seguías** y sigue con la próxima.
   - Si el perfil no existe: la marca **cuenta no encontrada**.
3. Hace clic en "Siguiendo" y después en "Dejar de seguir" / "Unfollow" en el menú.
4. **Verifica** que el botón ahora diga "Seguir". Solo así la marca **hecho**.
5. Sigue con la próxima sin esperar.

**Frenos de seguridad, que pausan todo y avisan en la UI:**
- Instagram muestra "Intentá más tarde", "Action blocked", un challenge o una verificación.
- La sesión se cerró: aparece la pantalla de login.
- Se llegó al límite diario.
- 3 errores seguidos.

Los selectores deben funcionar con Instagram en **español e inglés** y estar en un solo módulo, para ajustarlos fácil si Instagram cambia su web.

## 7. Datos (SQLite)
- `accounts`: username, followed_since, en_export_actual (bool), status (`pendiente` | `en_cola` | `procesando` | `hecho` | `ya_no_seguia` | `no_encontrada` | `error`), last_error, updated_at
- `keep_list`: username, added_at
- `actions_log`: username, acción, resultado, timestamp (sirve para el límite diario y el historial)
- `imports`: fuente (`export` | `escaneo`), fecha_datos, importado_en, cantidades, completo (bool)
- `queue`: username, encolada_en, orden (sobrevive a reinicios)

## 8. Estructura del repo
```
reciprocal/
  pyproject.toml
  README.md               # GIF de demo + cómo exportar los datos + advertencias
  src/reciprocal/
    main.py               # FastAPI: rutas y arranque del worker
    importer.py           # parseo del export → listas
    db.py                 # SQLite
    worker.py             # cola, pausas, límites, frenos
    instagram.py          # Playwright: login, unfollow, escaneo, detección de estados (selectores acá)
    scanner.py            # escaneo de seguidores/seguidos: progreso, cancelación, merge con la lista
    templates/            # HTML + HTMX
  tests/
    fixtures/             # exports de ejemplo (formatos viejos y nuevos)
    test_importer.py
    test_worker.py        # lógica de cola y límites, con instagram.py simulado
    test_scanner.py       # escaneo con respuestas grabadas: completo, cancelado, bloqueado
```
`browser-profile/` y la base de datos van en `.gitignore`: tienen tu sesión.

## 9. Pruebas
- **Automáticas:** parser (formatos de export, mayúsculas, archivos múltiples), cálculo de la lista, cola (persistencia, paso al día siguiente), límite diario, frenos y escaneo (completo, cancelado, bloqueado), todo con el navegador simulado.
- **Manual:** dejar de seguir 2 o 3 cuentas de prueba y verificarlo en la app de Instagram. Escanear la cuenta real una vez y comparar los totales con los contadores del perfil. No hay forma de testear Instagram real automáticamente.

## 10. Etapas
1. Importar el export, armar la lista en la UI y la lista de "la sigo igual" (sin Instagram todavía).
2. Conectar Playwright: login con perfil persistente y unfollow de **una** cuenta con verificación.
3. Worker con cola persistente, pausas, límite diario (con paso al día siguiente), frenos y estados en vivo en la UI.
4. Escaneo desde Instagram (plan B): progreso, cancelación y convivencia con la cola.
5. README con GIF, tests y cosas finales.

## 11. Riesgos (aceptados)
- **Va contra los términos de uso de Instagram.** Los límites bajan el riesgo pero no lo eliminan: hay una advertencia visible en la app y en el README.
- **Instagram cambia su web** y se rompen los selectores. Por eso están aislados en `instagram.py`.
- **El export queda viejo.** Si alguien te siguió después, igual podría aparecer en la lista. Se mitiga con el escaneo (6.2), que trae los datos del momento.
- **El escaneo es más automatización.** Scrollear listas largas también tiene límites en Instagram. Se mitiga con el ritmo lento, el máximo de 2 por día y los mismos frenos que el worker.
- **Cuentas muy grandes** (miles de seguidores) pueden tardar muchos minutos en escanearse. Para esas, el export sigue siendo el camino recomendado.

## 12. Diseño de la UI
El diseño visual está definido en `design/HANDOFF.md` (tokens, pantallas, estados y accesibilidad), con las
pantallas de referencia en `design/Main.dc.html` y `design/Conectar.dc.html`. La UI se implementa siguiendo ese
documento, con HTML + HTMX como dice la sección 4. Los `.dc.html` son referencia visual, no código para copiar.

## 13. Queda a criterio del que lo construye
- Selectores exactos de Playwright.
- Valores por defecto finos (pausas y límite) dentro de rangos conservadores.
