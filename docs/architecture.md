# Arquitectura de Recíproco

Este documento explica cómo está armada la app, por qué se eligió cada pieza y contra qué
alternativas se comparó. Está pensado para aprender: cada decisión dice qué problema resuelve,
qué cuesta y cuándo dejaría de ser la mejor opción.

> Para *qué* hace la app, mirá la spec: [`docs/plans/2026-12-04-unfollow-tool-design.md`](plans/2026-12-04-unfollow-tool-design.md).
> Este documento es sobre el *cómo*.

---

## 1. La foto completa

Recíproco es un **monolito chico que corre en tu compu**: un solo proceso de Python que sirve la
web, guarda los datos y maneja el navegador.

```mermaid
flowchart LR
    U["Vos, en el navegador<br/>localhost:8000"]
    subgraph P["Un solo proceso de Python (uv run app)"]
        direction TB
        W["FastAPI + Jinja + HTMX<br/>main.py"]
        I["Importador<br/>importer.py"]
        Q["Worker de la cola<br/>worker.py"]
        S["Escáner<br/>scanner.py"]
        A["Adaptador de Instagram<br/>instagram.py"]
    end
    DB[("SQLite<br/>reciprocal.db")]
    B["Chromium visible<br/>perfil en browser-profile/"]
    IG(("instagram.com"))

    U -- "HTML parcial (HTMX)" --> W
    W --> I
    W --> Q
    W --> S
    I --> DB
    Q --> DB
    S --> DB
    W --> DB
    Q --> A
    S --> A
    A --> B --> IG
```

Cada módulo tiene un solo trabajo:

| Módulo | Responsabilidad | Sabe de Instagram? |
|---|---|---|
| `main.py` | Rutas HTTP, plantillas, arranca y apaga el worker | No |
| `importer.py` | Leer el export (zip o JSON) y calcular "no me siguen" | No |
| `db.py` | Esquema SQLite y consultas de la lista | No |
| `worker.py` | Cola, pausas, límite diario, frenos | Solo el *resultado* (`Status`) |
| `scanner.py` | Orquestar un escaneo: progreso, cancelación, publicar | Solo a través de la sesión |
| `instagram.py` | Playwright: login, unfollow, escaneo, **todos los selectores** | Sí, es el único |

Esa última columna es la idea más importante del diseño: **solo un archivo sabe cómo es la web
de Instagram**. Volvemos a eso en la sección 7.

---

## 2. Local vs. nube

**Elegido:** app local, un solo usuario, en tu compu.

**Comparado con:** un servicio web en la nube (tipo las apps de "unfollowers" que ya existen).

| | Local (elegido) | Nube |
|---|---|---|
| Contraseña | Nunca sale de tu compu: iniciás sesión vos en la ventana | El servicio necesita tu sesión o tu contraseña |
| Riesgo de bloqueo | Las acciones salen de **tu** IP y **tu** navegador de siempre | Salen de IPs de datacenter, que Instagram mira con lupa |
| Costo | Cero | Servidores, dominio, base de datos |
| Disponibilidad | La app tiene que estar abierta para que la cola avance | Corre 24/7 |
| Multiusuario | No | Sí |

**Por qué ganó local:** los dos anti-objetivos de la spec ("que Instagram bloquee la cuenta" y
"que el programa pida tu contraseña") son mucho más fáciles de cumplir si todo pasa en tu
máquina. Lo que perdés (que corra con la compu apagada) no importa: la cola espera a que la vuelvas a abrir.

**Cuándo cambiaría:** si fuera un producto para muchos usuarios. Ahí aparecen login propio,
aislamiento entre cuentas, colas compartidas y un problema legal serio con los términos de
Instagram.

---

## 3. Monolito vs. servicios separados

**Elegido:** un solo proceso. FastAPI sirve la web y, **en el mismo event loop**, corre el
worker como una tarea de `asyncio` (`main.py`, función `lifespan`).

**Comparado con:** la arquitectura "de libro" para trabajos en segundo plano: web + broker
(Redis/RabbitMQ) + workers separados (Celery, RQ, Dramatiq).

```mermaid
flowchart LR
    subgraph Elegido
        direction LR
        F1["FastAPI"] --- T1["tarea asyncio:<br/>worker.run()"]
        T1 --- D1[("SQLite")]
    end
    subgraph Alternativa["Alternativa clásica"]
        direction LR
        F2["FastAPI"] --> R[("Redis")]
        R --> C["Celery worker<br/>(otro proceso)"]
        C --> D2[("PostgreSQL")]
        F2 --> D2
    end
```

| | Un proceso (elegido) | Web + broker + workers |
|---|---|---|
| Cosas para instalar | Python | Python + Redis + procesos supervisados |
| Arranque | `uv run app` | Docker Compose o varios terminales |
| Escala horizontal | No | Sí, sumás workers |
| Compartir el navegador | Trivial: es el mismo objeto en memoria | Difícil: un navegador no se puede mandar por la red |

**Por qué ganó:** el cuello de botella **no es la CPU sino Instagram**: procesamos *una* cuenta
por vez, con una pausa entre cuentas, *a propósito*. Más workers no ayudarían; al contrario,
romperían el ritmo seguro. Y el worker y el escáner necesitan **el mismo navegador** con tu sesión: en un solo
proceso eso es pasarles el mismo objeto `InstagramSession`.

**El costo que pagamos:** las rutas que tocan el worker son `async def`, porque comparten una
conexión de SQLite que vive en el event loop. Las rutas que solo leen la lista son `def` comunes
con su propia conexión. Es una regla para recordar, no un problema.

---

## 4. Frontend: HTMX vs. una SPA

**Elegido:** HTML renderizado en el servidor con Jinja, y **HTMX** para las partes dinámicas.

**Comparado con:** una SPA en React (o Vue/Svelte) que consume una API JSON.

Con HTMX, un botón dice qué pedir y dónde poner la respuesta, y el servidor devuelve **HTML**,
no JSON:

```html
<button hx-post="/accounts/lucia.codes/unfollow"
        hx-target="#row-lucia.codes" hx-swap="outerHTML">Dejar de seguir</button>
```

El servidor responde con la fila nueva ya dibujada ("En cola") y HTMX la reemplaza. No hay
estado en el navegador que sincronizar.

| | HTMX (elegido) | SPA en React |
|---|---|---|
| Lenguajes | Python + HTML | Python + TypeScript |
| Build | Ninguno (htmx es un archivo en `static/`) | Bundler, `node_modules`, etc. |
| Dónde vive el estado | En el servidor (SQLite) | Duplicado: servidor + cliente |
| Interacciones muy ricas (drag & drop, editores) | Se complica | Natural |

**Por qué ganó:** la UI es una lista con botones y unos contadores. El estado real (quién está
en cola, cuántos van hoy) **vive en el servidor de todas formas**, porque lo maneja el worker.
Una SPA tendría que copiar ese estado y mantenerlo sincronizado; con HTMX el servidor es la
única fuente de verdad.

### Cómo se ve "en vivo" sin WebSockets

El panel del día hace **polling** cada 2 segundos (`hx-trigger="every 2s"` en `_day.html`). La
respuesta de `/live` trae el panel y, además, fragmentos **out-of-band** (`hx-swap-oob`) que
HTMX ubica por `id` en otras partes de la página: el aviso de freno, el título con el contador
y las filas que cambiaron desde el pedido anterior (`?since=`), además de la que se está
procesando. Reenviar toda la cola en cada pedido congelaba la página con cientos de cuentas
encoladas.

**Comparado con WebSockets o Server-Sent Events:** son más eficientes y "empujan" los cambios,
pero suman una conexión persistente, reconexiones y más código. Para una persona mirando una
lista que cambia cada pocos segundos, un pedido chiquito cada 2 segundos a `localhost` es
gratis. Si hubiera miles de usuarios, cambiaríamos a SSE.

---

## 5. Base de datos: SQLite vs. PostgreSQL

**Elegido:** SQLite, un archivo (`reciprocal.db`), con `journal_mode = WAL`.

**Comparado con:** PostgreSQL (lo comparamos en la spec, sección 3).

| | SQLite (elegido) | PostgreSQL |
|---|---|---|
| Instalación | Viene con Python | Servidor aparte o Docker |
| Backup | Copiar un archivo | `pg_dump` |
| Escrituras concurrentes | Una a la vez (alcanza de sobra acá) | Muchas |
| Varios usuarios / varias máquinas | No | Sí |

**Por qué ganó:** hay **un** usuario, unos miles de filas como mucho y una escritura cada
pocos segundos. SQLite está hecho exactamente para esto. El modo **WAL** deja que la web lea
mientras el worker escribe sin bloquearse.

**Detalle de diseño que vale la pena mirar:** las fechas se guardan como texto ISO en **hora
local**, no en UTC. Suena raro, pero el límite diario (si lo configurás) cuenta por *tu*
día, y comparar `created_at >= '2026-12-04'` contra tu medianoche es directo. En un sistema con usuarios en
varias zonas horarias, esto sería un error; acá es lo correcto.

---

## 6. La cola: persistente en SQLite

**Elegido:** la cola es la tabla `queue` (con una columna `position`) y el worker es un loop
de `asyncio` que toma la primera fila.

**Comparado con:**

1. **Una cola en memoria** (`asyncio.Queue`): más simple, pero si cerrás la app perdés todo lo
   que encolaste. La spec pide que "si cerrás la app, al abrirla sigue donde quedó".
2. **Un broker (Redis, RabbitMQ):** persistente y potente, pero es otro servicio para instalar,
   y ya tenemos una base de datos que persiste.

Este patrón se llama **cola respaldada por base de datos** (*database-backed job queue*). Es
lo que usan herramientas serias como Solid Queue (Rails) o `django-q` con ORM: para volúmenes
chicos, la base que ya tenés es la mejor cola.

### Ciclo de vida de una cuenta

```mermaid
stateDiagram-v2
    [*] --> pending: aparece en el export o el escaneo
    pending --> queued: Dejar de seguir (responde al instante)
    queued --> pending: Cancelar
    queued --> processing: el worker la toma
    processing --> done: Instagram confirmó "Seguir"
    processing --> not_following: ya decía "Seguir"
    processing --> not_found: el perfil no existe
    processing --> error: algo falló
    processing --> queued: freno (bloqueo, challenge, sesión cerrada)
```

Fijate en la última flecha: si Instagram frena, la cuenta **vuelve a la cola, primera en la
fila**, en vez de marcarse como error. No se pierde y no se saltea.

### Cómo se recupera de un corte

Si la app se cierra *mientras* procesa una cuenta, esa cuenta queda `processing` en la base.
Al arrancar, `Worker._restore()` la devuelve a `queued` y además:

- recalcula cuándo puede hacer el próximo unfollow (la pausa entre cuentas **sobrevive al
  reinicio**, así que reiniciar no sirve para saltearla);
- si lo último que pasó fue un freno, **arranca pausado**. Reabrir la app nunca vuelve sola a
  Instagram después de un bloqueo.

Esto es **diseñar para fallar seguro** (*fail-safe*): ante la duda, el sistema elige la opción
que no puede hacer daño.

### Respuesta instantánea + trabajo lento

Tocar "Dejar de seguir" solo inserta una fila y despierta al worker (`Worker.wake()`), y
responde en milisegundos. El trabajo lento (abrir el perfil, tocar botones, esperar) lo hace el
worker por detrás. Es el patrón clásico **request/response desacoplado de la ejecución**: la
UI nunca espera a Instagram.

---

## 7. Instagram: por qué un navegador real

**Elegido:** Playwright controlando un **Chromium visible** con un **perfil persistente**
(`browser-profile/`). Iniciás sesión vos, a mano, una vez.

**Comparado con:**

| Opción | Problema |
|---|---|
| **API oficial de Instagram (Graph API)** | No permite dejar de seguir ni listar seguidos de una cuenta personal. Directamente no sirve. |
| **APIs no oficiales** (`instagrapi` y similares) | Necesitan tu **contraseña**, imitan la app del celular y son la forma más rápida de que te bloqueen. Rompe dos anti-objetivos a la vez. |
| **Pedidos HTTP directos** (copiar cookies y llamar endpoints internos) | Frágil, fácil de detectar, y hay que reimplementar firmas y tokens que cambian seguido. |
| **Navegador headless** (invisible) | Más fácil de detectar como bot, y no ves qué pasa. |
| **Navegador visible con tu sesión (elegido)** | Más lento, pero hace exactamente lo que harías vos, desde tu compu. |

**Por qué ganó:** es la única opción que cumple a la vez "sin contraseña" y "bajo riesgo de
bloqueo". La lentitud no es un costo: igual vamos despacio a propósito.

### Lectura del escaneo: escuchar en vez de raspar

Para leer tus listas, `instagram.py` **escucha las respuestas JSON que la propia página ya
pide** mientras scrollea (`page.on("response")`), y lee el HTML solo como respaldo. No llama a
ningún endpoint por su cuenta: solo mira lo que la página ya recibió. Los datos llegan
completos y estructurados, y se rompe menos que leer el HTML, que cambia seguido.

### El patrón: adaptador (y por qué todos los selectores viven en un archivo)

`instagram.py` es un **adaptador** (en arquitectura hexagonal, un *adapter* detrás de un
*port*). El resto de la app no sabe qué es un botón ni un selector: le pide
`unfollow("lucia.codes")` y recibe un `Result` con un `Status` (`done`, `blocked`,
`logged_out`, …).

```mermaid
flowchart LR
    W["worker.py"] -- "unfollow(username)" --> P{{"InstagramClient<br/>(Protocol)"}}
    P -. implementa .-> R["InstagramSession<br/>(Playwright real)"]
    P -. implementa .-> F["FakeInstagram<br/>(tests)"]
```

En `worker.py`, `InstagramClient` es un `Protocol`: cualquier objeto con un método
`unfollow()` que devuelva un `Result` sirve. Esto da dos beneficios enormes:

1. **Cuando Instagram cambia su web** (pasa seguido), se toca **un solo archivo**. Todos los
   selectores y textos en español e inglés están al principio de `instagram.py`.
2. **Los tests no tocan Instagram nunca.** Le pasamos al worker un `FakeInstagram` que devuelve
   lo que queramos (`BLOCKED`, `ERROR`…) y probamos la cola, los límites y los frenos en
   milisegundos.

---

## 8. Los frenos: un *circuit breaker*

En sistemas distribuidos, un **circuit breaker** es un interruptor que, cuando un servicio
externo empieza a fallar, **corta los pedidos** en vez de seguir insistiendo. Los frenos del
worker son exactamente eso, con Instagram como servicio externo:

| Disparador | Qué hace |
|---|---|
| "Intentá más tarde" / "Action blocked" | Pausa todo hasta que toques Reanudar |
| Challenge o verificación | Pausa todo |
| Aparece el login (sesión cerrada) | Pausa todo |
| 3 errores seguidos | Pausa todo |
| Límite diario (si está configurado) | Espera sola hasta la medianoche |

Hay una diferencia con el circuit breaker de libro: el clásico se **reabre solo** después de un
tiempo ("half-open"). Acá **no**: lo reanudás vos. Ante un bloqueo de Instagram, reintentar
automáticamente es justo lo que empeora las cosas. La única excepción es el límite diario,
que no es una falla sino una cuota.

El escáner comparte el mismo navegador, así que también comparte los frenos: si un escaneo se
encuentra con un bloqueo, llama a `Worker.brake()` y la cola también se pausa.

---

## 9. De dónde sale la lista: dos fuentes, una sola regla

**Elegido:** dos fuentes que terminan en el mismo lugar.

- **Export oficial** (`importer.py`): legal, no automatiza nada, pero tarda en llegar y queda
  viejo.
- **Escaneo** (`scanner.py`): datos del momento, pero es más automatización y es lento en
  cuentas grandes.

Las dos hacen lo mismo al final: marcan qué cuentas están en la lista actual
(`in_current_export`) **sin borrar nada**. "La sigo igual", el historial y el estado de cada
cuenta sobreviven a una reimportación.

### La regla de oro: los datos parciales no reemplazan la lista

Si el escaneo se corta a la mitad (lo cancelaste, Instagram te frenó, se cerró la sesión),
**no publica nada**. Con la lista de seguidores incompleta, gente que sí te sigue aparecería
como que no, y podrías dejar de seguirla por error (un anti-objetivo).

Para lograrlo, el escaneo se **reserva** primero como una fila en `imports` con
`complete = 0`, y solo al final, en una única transacción, se marca `complete = 1` y se
actualiza la lista. Es **todo o nada**: lo mismo que garantiza una transacción de base de
datos, aplicado a un proceso de varios minutos.

### Tolerancia: exacto vs. "suficientemente completo"

El contador del perfil cuenta cuentas desactivadas o restringidas que nunca aparecen en la
lista, así que leído y contador casi nunca coinciden exacto. Se acepta el escaneo cuando la
lista **dejó de crecer** y la diferencia es de como mucho 1% (mínimo 2 cuentas), y la UI avisa:
"Faltaron 2 seguidores que Instagram no muestra". Es un compromiso explícito entre utilidad
(que el escaneo termine alguna vez) y seguridad (no inventar datos), y cada unfollow lo seguís
eligiendo vos.

---

## 10. Testear sin tocar Instagram

La regla del proyecto es que los tests **nunca** tocan Instagram real. La arquitectura lo hace
posible con **inyección de dependencias**: las piezas lentas o externas entran por parámetro.

| Pieza | En producción | En los tests |
|---|---|---|
| Instagram | `InstagramSession` (Playwright) | `FakeInstagram`, o páginas HTML locales servidas a Chromium |
| Reloj | `datetime.now` | un reloj falso que podés adelantar ("ya es mañana") |
| Espera | `asyncio.sleep` | una función que no espera |
| Azar de las pausas | `random.Random()` | uno con semilla fija |

Así se prueba en milisegundos que "al llegar al límite se frena y sigue mañana", sin esperar
un día ni hacer cientos de unfollows de verdad.

---

## 11. Si esto creciera

Ninguna decisión es "la mejor" en abstracto: es la mejor **para este tamaño y estos riesgos**.
Si Recíproco pasara a ser un producto con muchos usuarios:

| Hoy | Mañana | Por qué |
|---|---|---|
| SQLite | PostgreSQL | Escrituras concurrentes de muchos usuarios |
| Worker en el mismo proceso | Workers separados con un broker | Escalar y aislar fallas |
| Polling cada 2 s | Server-Sent Events | Miles de pestañas abiertas |
| Un perfil de navegador | Un perfil aislado por usuario, en máquinas separadas | Seguridad entre cuentas |
| Hora local | UTC + zona horaria por usuario | Usuarios en varios países |

Lo que **no** cambiaría: el adaptador de Instagram aislado, la cola persistente, los frenos que
no se reabren solos y la regla de que los datos parciales no reemplazan la lista. Esas son
decisiones sobre *seguridad*, no sobre *tamaño*.

---

## Glosario rápido

- **Monolito:** una sola aplicación desplegada como una unidad. No es una mala palabra: es el
  punto de partida correcto para la mayoría de los proyectos.
- **Event loop / `asyncio`:** un solo hilo que alterna entre tareas mientras esperan (red,
  disco, `sleep`). Permite que la web y el worker convivan sin hilos.
- **HTMX:** una librería que deja que el HTML haga pedidos y reemplace partes de la página con
  la respuesta del servidor.
- **Out-of-band swap:** una respuesta HTMX que, además del fragmento principal, actualiza
  otros elementos de la página por `id`.
- **Cola respaldada por base de datos:** los trabajos pendientes son filas de una tabla.
- **Adaptador (patrón *adapter*):** una pieza que traduce entre tu app y un sistema externo,
  para que el resto del código no dependa de sus detalles.
- **`Protocol` (Python):** una interfaz por "forma": cualquier objeto con los métodos
  correctos sirve, sin heredar de nada.
- **Circuit breaker:** un interruptor que deja de llamar a un servicio que está fallando.
- **Fail-safe:** ante un error o una duda, el sistema queda en el estado que no puede hacer
  daño.
- **Inyección de dependencias:** pasar las piezas externas (reloj, red, navegador) como
  parámetros, para poder reemplazarlas en los tests.
