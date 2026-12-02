# Plan de trabajo: modal de tipo de análisis, carga de imágenes con cualquier nombre y soporte de ZIP

- **Repositorio:** `SteinDevlop/Manga-AI-SemiAuto-Colorizer`
- **Rama analizada:** `feat/fast-analysis-multi-image` (commit `9bd7ad7`)
- **Alcance de este documento:** diagnóstico y plan. No se modificó código de la aplicación.
- **Convención de este archivo:** `archivo:línea` apunta al código de la rama analizada.

---

## 0. Resumen ejecutivo

Se pidieron tres cosas:

1. Que el tipo de análisis (modo **Rápido** o **Completo**) se elija en un **modal** que aparece al pulsar "Crear proyecto", y no en un bloque estático dentro del formulario.
2. Que subir una imagen funcione con **cualquier nombre** (`1.webp`, `hola.webp`, `1.png`, `capitulo final.jpg`...).
3. Que se puedan subir **archivos ZIP**: se extraen, se cargan las imágenes una por una y se encolan.

Después de leer el código, la conclusión más importante es esta:

> **No encontré ninguna línea que exija nombres numéricos.** El orden natural (`natural_sort_key`) maneja cualquier nombre. Lo que "rompe todo" al subir imágenes son otras causas, que además se disparan con facilidad cuando se prueba repetidamente con las mismas imágenes de prueba (`1.png`, `2.png`...). Las tres más graves:
>
> 1. **Un `hash_sha256` único a nivel global** en la tabla `images` combinado con una comparación que **nunca es verdadera** (`str == UUID`). Cualquier imagen repetida (en el mismo lote, en reintentos o en otro proyecto) provoca un `IntegrityError` → HTTP 500, con registros ya guardados a medias.
> 2. **El flujo del modo Rápido es un callejón sin salida**: tras subir, el proyecto pasa a la etapa `analysis`, que los proyectos fast tienen prohibida, y **ninguna pantalla llama al endpoint que encola el procesamiento**.
> 3. **Un timeout de 15 s para todas las peticiones, incluidas las subidas**, y una barra de progreso simulada.

Además hay dependencias indirectas del nombre (el tipo MIME que declara el navegador a partir de la extensión, y un mapa `nombre → orden` que colapsa nombres repetidos), que explican por qué algunos nombres sí fallan. Se detallan en la sección 2.

**Lo que no pude hacer:** levantar PostgreSQL, Redis ni el navegador en este entorno. Los hallazgos son lectura de código más dos comprobaciones aisladas ejecutadas en Python (orden natural y comparación `str`/`UUID`). Los puntos marcados como *hipótesis* deben reproducirse en la Fase 0 antes de corregirlos.

### Tabla de hallazgos

| ID | Severidad | Resumen | Dónde |
|----|-----------|---------|-------|
| A1 | Alto | Selector de modo estático, no modal | `Projects.tsx:275-316` |
| A2 | **Crítico** | El formulario del Dashboard nunca puede crear proyectos (falta `processing_mode`) | `Dashboard.tsx:73`, `projects.py:126-135` |
| A3 | Medio | Tres puntos de entrada "Nuevo proyecto" con comportamientos distintos | `Layout.tsx:95`, `Dashboard.tsx:128,213`, `Projects.tsx:229,331` |
| A4 | Bajo | Modal de borrado construido con `document.createElement` y `alert()` | `Projects.tsx:135-217` |
| A5 | Medio | Portadas rotas en el Dashboard (no antepone la URL del API) | `Dashboard.tsx:113-116` |
| B1 | **Crítico** | `hash_sha256` único global + `str == UUID` siempre falso → 500 y guardado parcial | `images/models.py:63`, `0007:76,79`, `projects.py:266` |
| B2 | Alto | Se confía en el `Content-Type` que declara el cliente; los validadores reales existen pero no se usan | `projects.py:219`, `pages.py:62`, `Upload.tsx:89` |
| B3 | Alto | Mapa `nombre → orden` colapsa nombres repetidos; la UI también mapea por nombre | `projects.py:292-295,320`, `Upload.tsx:143-156` |
| B4 | Alto | Timeout de 15 s en toda petición (incluye subidas); progreso falso | `client.ts:15,25,70`, `Upload.tsx:130-135` |
| B5 | Medio | Lectura completa en memoria, commit por imagen, no atómico, error 500 con texto crudo | `projects.py:234,303-352,395-400` |
| B6 | Medio | Extensión guardada derivada del nombre (`.bin` si es larga o rara) | `storage/service.py:41-54` |
| B7 | Bajo | Orden natural con rarezas (prefijos, letras antes que números) y desempate frágil | `repositories.py:26-46`, `projects.py:293` |
| B8 | Medio | Cero soporte de ZIP; `accept` y validación MIME lo bloquean; modo Completo limitado a 1 archivo | `Upload.tsx:19,77-96,277`, `projects.py:192` |
| B9 | Medio | La API devuelve rutas absolutas del servidor (`ruta_archivo`, `resultado_ruta`) | `projects.py:341,432,439,598,605` |
| C1 | **Crítico** | Un proyecto fast no puede llegar a Colorización (etapas) | `Upload.tsx:166-169`, `projects.py:673,715,749-765`, `ProjectLayout.tsx:141-161` |
| C2 | **Crítico** | Ninguna UI llama a `POST /projects/{id}/process`; `ColorizeStage` solo sirve al modo Completo | `ColorizeStage.tsx:50,97,177`, `projects.py:458-544` |
| C3 | Bajo | Docstring dice "worker GPU" pero la cola es `WORKER_CPU_QUEUES` | `colorization_tasks.py:912,930` |
| D1 | Medio | Sin pruebas backend de `/images` ni `/process`; contratos sin documentar | `backend/tests/`, `docs/contratos/api-endpoints.md` |

---

## 1. Método y alcance

**Leído a fondo:**

- Frontend: `Projects.tsx`, `Dashboard.tsx`, `Upload.tsx`, `ColorizeStage.tsx`, `ProjectLayout.tsx`, `App.tsx`, `api/client.ts`, `index.css` (bloque de modal).
- Backend: `api/routes/projects.py` (completo), `api/routes/pages.py`, `modules/images/{models,repositories}.py`, `alembic/versions/0007_processing_mode_and_images.py`, `infrastructure/storage/service.py`, `modules/assets/validators.py`, `application/use_cases/{create_project,upload_file}.py`, `workers/tasks/colorization_tasks.py` (tarea `process_fast_project`), `core/config.py`.
- Repositorio: `AGENTS.md`, `PLAN_DE_TRABAJO.md` (plan anterior del rediseño), cobertura de pruebas.

**Comprobaciones ejecutadas (Python aislado, sin base de datos):**

```text
orden natural de ["hola.webp","1.png","10.png","2.png","a1","a1b","001.webp","zeta", ...]
  -> ['a1b','a1','Capítulo 3 - página 12.JPG','hola.webp','zeta','日本語.png','1.png','1.png','001.webp','2.png','10.png']
  (no falla con ningún nombre; letras antes que números; 'a1b' antes que 'a1')

dict(compute_orden_positions([("1.png","a"),("1.png","b"),("2.png","c")]))
  -> {'1.png': 1, '2.png': 2}      # dos '1.png' colapsan en una sola clave

str(uuid4()) == uuid4()  ->  False  # la comparación de projects.py:266
```

**No verificado (se reproduce en la Fase 0):** comportamiento real de `File.type` por navegador/SO, nombres exactos de constraints en PostgreSQL, límites de multipart de Starlette, y el estado actual de la suite de pruebas. La bitácora de `PLAN_DE_TRABAJO.md` (17-nov) menciona fallos preexistentes: 2 tests de backend, `typecheck` y varios tests de frontend. Hay que medir la línea base antes de empezar.

---

## 2. Diagnóstico detallado

### Bloque A — Creación de proyecto y modal

**A1. El selector de modo es estático.** `Projects.tsx:275-316` renderiza un `<form>` con nombre, descripción, un `<fieldset>` con dos radios (`complex`, `fast`) y el botón. Todo está visible antes de crear, que es lo que no se quiere. `MODE_DESCRIPTIONS` (`:21-24`) ya contiene los textos que sirven de base para el modal.

**A2. Crear desde el Dashboard siempre falla.** `Dashboard.tsx:68-88` llama `api.createProject(nombre, descripcion)` sin tercer argumento. `client.ts:127-131` hace `JSON.stringify({ nombre, descripcion, processing_mode })`; `undefined` se omite del JSON. El backend (`projects.py:126-135`) responde `400 invalid_processing_mode` ("El campo 'processing_mode' es requerido"). Es decir: el formulario del Dashboard muestra un error en cada intento. (Nota: el caso de uso `CreateProjectUseCase` sí tolera `None` y usa `"complex"` por defecto, `create_project.py:79`; es la ruta HTTP la que lo rechaza.)

**A3. Tres entradas distintas a "Nuevo proyecto".**
- `Layout.tsx:95`: navega a `/projects`.
- `Dashboard.tsx:128` y `:213`: navegan a `/projects` (y además hay un formulario propio roto, A2).
- `Projects.tsx:229` y `:331`: hacen scroll y foco al input (`focusNombre`, `:91-95`).

**A4. Modal de borrado imperativo.** `Projects.tsx:135-217` crea nodos con `document.createElement` y estilos inline, sin foco atrapado, sin cierre con Esc, con `alert()` en los errores (`:203,205`). Ya existe una clase reutilizable `.modal-backdrop` / `.modal-card` (`index.css:258-280`, usada por `Review.tsx:58-72`), pero usa `display: none/grid` (no se puede animar la entrada) y su `max-width` es 460 px.

**A5. Portadas rotas en el Dashboard.** `Dashboard.tsx:113-116` devuelve `p.portada` tal cual. El backend entrega rutas relativas `/files/previews/...` (`public_preview_url`, `storage/service.py:151-164`). `Projects.tsx:50-53` y `ProjectLayout.tsx:58-62` sí anteponen el host del API; el Dashboard no, así que la imagen se pide al origen del frontend (:5173) y da 404. Tipos y helpers (`ProjectCard`, `stageLabel`, `projectCover`) están duplicados en Dashboard y Projects.

### Bloque B — Carga de imágenes ("se rompe todo")

**B1. Hash único global + comparación imposible (causa más probable del "se jode todo").**

- `images/models.py:63`: `hash_sha256 ... unique=True`. La migración lo refuerza dos veces: `UniqueConstraint("hash_sha256")` (`0007:76`) e índice único (`0007:79`). La unicidad es **global**, no por proyecto.
- `projects.py:266`: `if existing is not None and str(existing.project_id) == project_id`. Pero `project_id` es `UUID` (parámetro de ruta, `:181`). `str == UUID` es siempre `False` (comprobado). La detección de duplicados nunca se activa.
- Resultado: cuando llega una imagen cuyo hash ya existe (mismo proyecto, otro proyecto, o repetida dentro del mismo lote) se llega a `image_repo.create(...)` (`:322`), que hace `commit` por imagen (`repositories.py:103-113`), PostgreSQL rechaza con `IntegrityError`, y el `except Exception` genérico (`:395-400`) devuelve **500 con el texto crudo de la excepción** (`detail=str(exc)`).
- Efecto en cascada *(inferido, no reproducido)*: las imágenes anteriores del lote ya quedaron confirmadas en base de datos; el frontend ve un fallo total (`Upload.tsx:192-199`); el usuario reintenta y **todas** esas imágenes ya son duplicados, así que vuelve a fallar. Además la sesión no se revierte tras el error. Con imágenes de prueba reutilizadas (`1.png`, `2.png`) en proyectos distintos se produce de inmediato.

**B2. Validación por lo que declara el cliente.**
- Backend: `projects.py:219` y `pages.py:62` comparan `file.content_type` con `["image/png","image/jpeg","image/webp"]`. Ese valor lo envía el navegador, derivado de la **extensión** del archivo. Un archivo sin extensión, con extensión poco común o con `type` vacío se rechaza aunque sea una imagen válida. *(Hipótesis: el comportamiento exacto varía por navegador y sistema operativo; se confirma en Fase 0.)*
- Frontend: `Upload.tsx:89` repite la comprobación con `f.type`, y `:277` limita el selector con `accept="image/png,image/jpeg,image/webp"`.
- Ya existe lo necesario para validar el contenido real: `modules/assets/validators.py` (`validate_content_matches_extension`, firmas mágicas, etc.) y `Pillow==13.0.0` y `filetype==1.2.0` están en `requirements.txt`. **Ninguna de las dos rutas (`projects.py`, `pages.py`) importa esos validadores.**
- `ancho` y `alto` se guardan siempre `None` (`projects.py:328-329`, `pages.py:156-157`).

**B3. Dependencia indirecta del nombre: mapa por nombre.**
- `projects.py:292-295` construye `dict(compute_orden_positions(items))` indexado por nombre de archivo y `:320` hace `orden_map[fname]`. Dos archivos con el mismo nombre (algo normal en ZIP con carpetas: `cap1/001.png`, `cap2/001.png`) colapsan en una clave: terminan con el mismo `orden` y se salta una posición (comprobado: `{'1.png': 1, '2.png': 2}`).
- `Upload.tsx:143-156` construye `storedByName` y `errorsByName` por `nombre_archivo_original`; nombres repetidos se pisan y los estados "Listo/Error" por archivo quedan mal asignados.

**B4. Timeout y progreso falsos.** `client.ts:15` fija `REQUEST_TIMEOUT_MS = 15000` y `request()` (`:25`) lo aplica a **todas** las llamadas, también a `uploadImages`/`uploadFile`. Un lote de varias imágenes de decenas de MB supera 15 s y la UI muestra "Tiempo de espera agotado" (`:70`) mientras el servidor sigue procesando. La barra de progreso (`Upload.tsx:130-135`) es un `setInterval` que sube a 90 % sin relación con el envío real.

**B5. Robustez del endpoint.** `projects.py:234` lee cada archivo completo en memoria; no hay tope por lote; se instancia `StorageService()` por archivo (`:260`) y de nuevo en `:302` y `:366`; se hace `commit` por imagen (no atómico); el error 500 expone `str(exc)` (`:399`).

**B6. Extensión guardada derivada del nombre.** `StorageService._safe_extension` (`storage/service.py:41-54`) devuelve `.bin` si el sufijo mide más de 10 caracteres o está en una lista corta; sin extensión devuelve `""`. Pillow abre por contenido, así que no debería romper la inferencia, pero el archivo en disco queda con una extensión que no refleja su formato. `generate_safe_internal_name` (`validators.py:374-417`) existe y no se usa.

**B7. Orden natural.** Funciona con cualquier nombre (comprobado), pero: los nombres que empiezan con letra salen **antes** que los que empiezan con número (`hola.webp` antes que `1.png`), y por el centinela `(2, 0, filename)` un nombre más corto puede ir después de uno más largo con el mismo prefijo (`a1b` antes que `a1`). El desempate usa `st_mtime` de un archivo temporal como **cadena** (`projects.py:293`), que es prácticamente el instante de la subida para todos. Hay que fijar una regla explícita y probarla, y desempatar por posición de llegada.

**B8. ZIP no existe.** El docstring lo dice (`projects.py:192`: "No .zip / archive support"); el selector lo filtra (`Upload.tsx:277`); la validación lo rechaza (`:19,89`). En modo Completo se bloquea más de un archivo (`Upload.tsx:77-83`) y el flujo usa otro endpoint (`POST /pages`, `pages.py`), con su propia validación duplicada.

**B9. Rutas absolutas en la respuesta.** Las respuestas incluyen `ruta_archivo` y `resultado_ruta` con rutas del disco del servidor (`projects.py:341,432,439,598,605`). `AGENTS.md` establece que lo que cruza procesos son `artifact_id`, nunca rutas. Conviene corregirlo al reescribir el DTO.

### Bloque C — El flujo del modo Rápido no se completa

**C1. Callejón sin salida de etapas.**
1. `Upload.tsx:166` llama `transitionStage(projectId, "complete", "upload")`.
2. El backend marca `upload` como completada y mueve `current_stage` a la **siguiente pendiente**, que es `analysis` (`projects.py:762-765`). No existe un orden de etapas propio del modo fast (`STAGE_ORDER` es único: `projects.py:42`, `ProjectLayout.tsx:19-27`).
3. `Upload.tsx:169` navega a `/colorize`. La guarda de ruta (`ProjectLayout.tsx:141-161`) solo permite la etapa actual o una completada previa, así que **redirige a `/analysis`**.
4. Para un proyecto fast, completar `analysis`/`character`/`mask`/`approve` está prohibido (`projects.py:673,715-716`), y completar `colorize` exige haber completado todas las anteriores (`:749-758`). No hay salida.

**C2. Nada encola el procesamiento.** El endpoint `POST /projects/{id}/process` (`projects.py:458-544`) y la tarea `process_fast_project` (`colorization_tasks.py:908-1053`, secuencial, una imagen en memoria a la vez, las fallidas no detienen el lote) existen, pero no hay ninguna referencia a `/process` en `frontend/src` (ni método en `client.ts`). Además `ColorizeStage.tsx:50,97,177` obtiene `project.pages?.[0]?.analysis_id`; en un proyecto fast `pages` está vacío, así que muestra "No hay análisis aprobado. Completa Aprobación primero." (`:99`). Tampoco hay endpoint para ver/descargar el resultado por imagen ni exportar el lote.

**C3.** El docstring de `process_fast_project` (`:930`) dice que corre en el worker GPU; el decorador la envía a `WORKER_CPU_QUEUES` (`:912`). Confirmar cuál es la intención.

### Bloque D — Pruebas y contratos

- No hay ninguna prueba backend que ejercite `POST /projects/{id}/images` ni `/process` (búsqueda en `backend/tests/`); solo `test_auth.py` usa un cliente HTTP. `test_natural_sort.py` cubre las funciones puras.
- `docs/contratos/api-endpoints.md` no documenta `/images` ni `/process`.
- `Projects.test.tsx` solo prueba el listado y el estado vacío (2 tests). Los e2e (`frontend/tests/*.spec.ts`) crean proyectos con el formulario actual y deberán ajustarse al modal.

---

## 3. Decisiones de diseño propuestas

Las marcadas **[CONFIRMAR]** necesitan una respuesta tuya antes de la Fase 4 (o antes, si afectan la UI).

### 3.1 Terminología de los dos modos **[CONFIRMAR]**

En el código: `fast` = varias imágenes, solo colorización (en la UI "Rápido"); `complex` = **una página** con análisis paso a paso (en la UI "Completo"). Tu descripción habla de "individual/sencillo" y "complicado". Propuesta de textos para el modal:

- **Rápido — "Sencillo"**: sube una o muchas imágenes (o un ZIP); se colorizan en cola, una tras otra, sin análisis previo.
- **Completo — "Paso a paso"**: una página con análisis de paneles, personajes y máscaras, aprobación y luego colorización.

Si por "individual" querías decir "una sola imagen", hay que decidir si el nombre en pantalla sigue ligado a `fast`/`complex` o se renombra la etiqueta. El valor guardado en base de datos (`fast`/`complex`) **no cambia**.

### 3.2 Modal de selección

Componentes nuevos (frontend):

- `components/Modal.tsx`: base accesible reutilizable (portal a `document.body`, `role="dialog"`, `aria-modal`, `aria-labelledby`, foco atrapado, cierre con Esc y clic en el fondo, bloqueo de scroll del `body`, devolución del foco al botón que lo abrió, animación de entrada).
- `components/NewProjectModal.tsx`: contenido del paso de elección.
- `components/useCreateProject.ts` (o similar): lógica común usada por Dashboard y Projects, para eliminar el formulario duplicado.

Flujo:

```text
[Nombre + Descripción] --Crear proyecto--> validar (nombre obligatorio)
        |                                         |
        |                                   abrir modal
        |                                         |
        |        elegir tarjeta (Rápido | Completo) → "Crear proyecto"
        |                                         |
        |            POST /projects {nombre, descripcion, processing_mode}
        |                    |                       |
        |            error de nombre repetido   éxito → navegar a /projects/:id
        |                    |
        +--- cerrar modal, marcar el campo nombre con el error
```

Especificación visual (coherente con la marca actual: tinta + bermellón, sombra dura de `.modal-card`):

- Dos **tarjetas grandes** como `radiogroup` (cada una `role="radio"`, navegables con flechas y Tab).
- Cada tarjeta: icono SVG propio (rayo para Rápido; capas/stepper para Completo), título, una frase, tres viñetas y una **mini ilustración CSS del flujo** (Rápido: `●━━━━●`; Completo: `●─●─●─●─●`). Etiqueta "Ideal para capítulos completos" / "Máximo control por página" (sin cifras de tiempo inventadas).
- Estado seleccionado: borde bermellón, marca ✓, ligero realce; *hover*: elevación y desplazamiento de la sombra dura.
- Aviso fijo abajo: "El modo no se puede cambiar después de crear el proyecto."
- Pie: **Cancelar** (outline) y **Crear proyecto** (bermellón, deshabilitado hasta elegir; sin opción preseleccionada para que la elección sea consciente). Estado "Creando…" con spinner y botones bloqueados.
- Animación: fondo en fade (150 ms), panel con escala/desplazamiento (200 ms, `--ease`), tarjetas con *stagger* corto. Respetar `prefers-reduced-motion`.
- CSS: añadir `.modal-card--wide` (≈ 760 px) y las animaciones. Como `.modal-backdrop` usa `display: none`, el modal se **monta/desmonta de forma condicional** para poder animar la entrada.
- Mobile: tarjetas en una columna; el pie queda pegado abajo.

Cambios en las pantallas:

- `Projects.tsx`: quitar el `<fieldset>` de radios (`:294-312`) y `processingMode`; el `onSubmit` abre el modal en vez de llamar a la API.
- `Dashboard.tsx`: reemplazar su formulario por el mismo flujo (corrige A2); usar el helper de portada compartido (corrige A5).
- Botones "+ Nuevo proyecto" (`Layout.tsx:95`, `Dashboard.tsx:128,213`, `Projects.tsx:229,331`): unificar en "ir a `/projects?nuevo=1`, enfocar el nombre". Alternativa si se prefiere: abrir un modal de dos pasos (nombre + tipo) desde cualquier pantalla. **[CONFIRMAR]**
- Migrar el modal de borrado (A4) a `Modal` y quitar los `alert()`.

### 3.3 Pipeline de ingesta de archivos (backend)

Un único servicio **`modules/ingest`** (o `application/use_cases/ingest_upload.py`) usado por `/projects/{id}/images` y por `/pages`, para eliminar la validación duplicada. Pasos por cada archivo recibido:

1. **Escritura en streaming a disco temporal** (por bloques, con conteo y tope; no `await file.read()` completo). Un directorio temporal por petición, limpiado en `finally`.
2. **Detección del tipo por contenido**, no por nombre ni por `Content-Type`:
   - ZIP: firma `PK\x03\x04` + `zipfile.is_zipfile` (también `.cbz`, que es un ZIP).
   - Imagen: `Pillow` (`Image.open` + `verify()`, reabrir para leer tamaño), formato permitido: PNG, JPEG, WebP. *(Opcional [CONFIRMAR]: BMP, TIFF, GIF convertidos a PNG al ingresar.)*
   - Rechazo por contenido peligroso con los validadores ya existentes (`_DANGEROUS_MAGIC`).
3. **Metadatos reales:** `ancho`, `alto`, `mime_type` y extensión de disco salen del **formato detectado** (`.png`/`.jpg`/`.webp`), no del nombre. Esto elimina el `.bin` y hace irrelevante el nombre original (`1`, `hola`, `Capítulo 3 final v2`, `日本語.png`...).
4. **Límites configurables** en `Settings` (nuevas variables con valores por defecto): `MAX_UPLOAD_BYTES` (ya existe, por archivo), `MAX_BATCH_FILES`, `MAX_BATCH_BYTES`, `MAX_ARCHIVE_BYTES`, `MAX_ARCHIVE_ENTRIES`, `MAX_ARCHIVE_UNCOMPRESSED_BYTES`, `MAX_IMAGE_PIXELS` (guarda contra imágenes-bomba; capturar `DecompressionBombError`).
5. **Deduplicación por proyecto:** hash SHA-256 contra las imágenes **del mismo proyecto** y contra el propio lote. Un duplicado es un resultado `skipped/duplicate`, **no** un error 500. La misma imagen puede existir en proyectos distintos.
6. **Orden:** `orden = base_del_proyecto + posición`, calculada sobre la lista de **objetos** (no un diccionario por nombre). Regla explícita (ver 3.5). Desempate por posición de llegada.
7. **Persistencia atómica:** guardar archivos, insertar todas las filas con una sola transacción (`add_all` + un `commit`); ante fallo, `rollback` y borrar los archivos ya copiados. Capturar `IntegrityError` y traducirlo a resultado por archivo.
8. **Miniatura de portada** de la primera imagen por orden (como hoy), *best effort*.
9. **Respuesta con resultados por archivo en el orden de entrada** (ver 3.6).

### 3.4 Soporte de ZIP (reglas de seguridad y comportamiento)

- **No usar nunca los nombres de las entradas como rutas.** Se lee el flujo de cada miembro y se escribe con un nombre interno propio (evita *zip-slip*). El nombre del miembro se guarda solo como texto (`nombre_archivo_original`), saneado: separadores `\`→`/`, sin componentes `..`, sin caracteres de control, longitud acotada.
- **Anti-bomba:** límites de nº de entradas, tamaño descomprimido total y por entrada, y ratio de compresión; el tope se aplica **mientras se lee** (las cabeceras del ZIP pueden mentir), no solo con `ZipInfo.file_size`.
- **Se ignoran** (informándolo como `skipped`): directorios, `__MACOSX/`, `._*`, `.DS_Store`, `Thumbs.db`, entradas que no son imagen.
- **Entradas cifradas** (`flag_bits & 0x1`) → error por entrada. **ZIP dentro de ZIP** → no se descomprime recursivamente (`nested_archive_not_supported`). **RAR/7z/CBR** → error claro `unsupported_archive`.
- **Nombres no UTF-8:** `zipfile` decodifica en cp437 si no está el bit UTF-8; intentar la recodificación `cp437 → utf-8` y conservar el original si falla (mejor esfuerzo).
- **Orden:** natural sobre la **ruta relativa completa** (carpeta y luego archivo), de modo que `cap1/2.png` < `cap1/10.png` < `cap2/1.png`.
- **Dentro del ZIP se aplican los mismos pasos 2-8** del pipeline (formato real, dedupe, límites).
- Un ZIP sin ninguna imagen válida → `422` con mensaje claro y detalle por entrada.

**[CONFIRMAR] ZIP en modo Completo.** El modo Completo trabaja con **una** página (`ColorizeStage` y otras pantallas usan `pages[0]`). Opciones:
- **(a, recomendada para esta entrega)** aceptar el ZIP en ambos modos, pero en Completo exigir que contenga exactamente **una** imagen válida; si trae más, mensaje claro: "El modo Completo admite una imagen. Este ZIP trae N; usa el modo Rápido o crea un proyecto por imagen."
- **(b)** crear automáticamente un proyecto Completo por cada imagen del ZIP.
- **(c)** soportar varias páginas por proyecto Completo (refactor grande; fuera de este plan).

### 3.5 Regla de orden natural (explícita y probada)

Orden por segmentos alternos texto/número: los números se comparan como enteros, el texto sin distinguir mayúsculas y con normalización Unicode. Un nombre que termina antes que otro con el mismo prefijo va primero (corrige `a1b` < `a1`). Propuesta de desempate: ruta completa, luego posición de llegada. **[CONFIRMAR]** si los nombres sin número (`hola.webp`) deben ir **al final** (como hoy: antes) o al principio; no cambia nada funcional, solo el orden de cola.

### 3.6 Contrato de la API de subida

`POST /api/v1/projects/{id}/images` (multipart, campo `files` repetido; acepta imágenes y ZIP). Respuesta `201` (o `207` si hay mezcla), conservando los campos actuales por compatibilidad y añadiendo:

```json
{
  "project_id": "…",
  "stored_count": 12,
  "skipped_count": 2,
  "error_count": 1,
  "stored": [ { "id": "…", "nombre_archivo_original": "cap1/001.png", "orden": 0, "ancho": 800, "alto": 1200, "mime_type": "image/png", "estado": "pending" } ],
  "errors": [ { "filename": "…", "code": "…", "message": "…" } ],
  "results": [
    { "index": 0, "filename": "capitulo.zip", "kind": "archive", "status": "ok", "entries": [
        { "path": "cap1/001.png", "status": "stored", "image_id": "…" },
        { "path": "__MACOSX/._001.png", "status": "skipped", "code": "ignored_entry" },
        { "path": "cap1/001_copia.png", "status": "skipped", "code": "duplicate" } ] },
    { "index": 1, "filename": "hola.webp", "kind": "image", "status": "stored", "image_id": "…" }
  ]
}
```

La UI asocia resultados **por `index`/`path`**, nunca por nombre. Códigos de error estables: `invalid_image`, `unsupported_format`, `file_too_large`, `batch_too_large`, `too_many_entries`, `archive_bomb_suspected`, `encrypted_entry`, `nested_archive_not_supported`, `unsupported_archive`, `duplicate`, `image_too_many_pixels`. Los DTO **no incluyen rutas del servidor** (B9): se exponen `id` y un endpoint de contenido (3.8).

### 3.7 Datos: migración `0008`

- Quitar la unicidad global de `images.hash_sha256` (constraint e índice únicos) y reemplazarla por **`UNIQUE (project_id, hash_sha256)`** más un índice normal por `hash_sha256`.
- Los nombres exactos del constraint y del índice en PostgreSQL deben leerse de la base real (`\d images`); el nombre por defecto del constraint sin nombre suele ser `images_hash_sha256_key`, pero **no asumirlo**: verificarlo y usarlo en `op.drop_constraint`.
- Actualizar `Image.__table_args__` para reflejar el cambio; añadir prueba de migración (arriba/abajo).
- Revisar la tabla `pages` (modo Completo): ya admite duplicados entre proyectos (`allow_duplicate_hash`); mantener coherencia.
- Riesgo a vigilar: el *backfill* de `0007` copia `pages` a `images`; si existían hashes repetidos entre proyectos en `pages`, esa migración habría fallado con la unicidad global. Si ya se aplicó correctamente en tu entorno, no hay acción.

### 3.8 Flujo del modo Rápido de extremo a extremo

**Modelo de etapas por modo** (corrige C1): función `stage_order_for(project)`:

- `complex` → `upload, analysis, character, mask, approve, colorize, export` (sin cambios).
- `fast` → `upload, colorize, export`.

Backend: `transition_stage`, `_progress_percentage` y la creación de proyecto usan el orden del modo; `GET /projects/{id}` y `GET /projects` devuelven `stage_order`. Frontend: `ProjectLayout` renderiza el stepper y la guarda con `project.stage_order`. `_COMPLEX_ONLY_STAGES` deja de ser necesario para el flujo normal (se conserva como defensa).

**Pantalla de Colorización para fast** (`FastColorizeStage`, elegida por `processing_mode`):

- Lista/cuadrícula de la cola en orden: miniatura, nombre, estado por imagen (`pending → queued → processing → done | failed`), error si falló.
- Selector de modelo (reutilizar el de `ColorizeStage`) y botón **"Iniciar cola"** → `POST /projects/{id}/process?model_id=…&infer_size=…` (añadir `api.processProject`).
- *Polling* cada 3 s a `GET /projects/{id}/images` (ya existe) para refrescar estados; barra de progreso global "N de M".
- Por imagen: ver resultado y descargar; reintentar las fallidas (endpoint nuevo `POST /projects/{id}/images/{image_id}/retry` o relanzar solo las `failed`).
- Exportar: `GET /projects/{id}/export.zip` con los resultados en orden (nombres de salida seguros), generado en streaming.
- Endpoints nuevos de contenido sin rutas expuestas: `GET /projects/{id}/images/{image_id}/original` y `/result`.
- Evitar doble encolado: si ya hay una cola activa para el proyecto, `POST /process` responde `409`.

**[CONFIRMAR] ¿Encolar automáticamente al terminar la subida?** Propuesta: **no**; se pasa a Colorización con la cola visible y el usuario elige modelo y pulsa "Iniciar cola". Si prefieres auto-inicio con el modelo por defecto, es un cambio pequeño.

### 3.9 Frontend de subida (`Upload.tsx`)

- Zona de arrastrar y soltar + botón de selección. `accept="image/*,.zip,.cbz,application/zip,application/x-zip-compressed"` y **sin** validar `File.type` en cliente (solo tamaño y un aviso si la extensión es claramente ajena); la validación autoritativa es la del servidor.
- Lista de archivos seleccionados con tamaño; los ZIP se marcan "ZIP: se extraerá al subir".
- **Progreso real** con `XMLHttpRequest` (`upload.onprogress`), cancelable; sin el timeout de 15 s (ver 3.10). Para lotes grandes, enviar en **tandas** de N archivos / M MB y mostrar el avance por tanda, de modo que un fallo no invalide todo el lote.
- Resultado por archivo y por entrada de ZIP (listo / omitido: motivo / error: motivo), asociado por `index`/`path`.
- Modo Completo: acepta una imagen o un ZIP de una imagen (ver 3.4); mensaje claro en otros casos.
- Tras subir, "Continuar a Colorización" (fast) o "Continuar a Análisis" (complex) según `stage_order`.

### 3.10 Cliente HTTP (`client.ts`)

- `request()` recibe `timeoutMs` opcional (por defecto 15 s para JSON); las subidas **no** usan ese temporizador (XHR propio con su propio manejo de cancelación y error de red).
- `uploadImages` pasa a un método con `onProgress`, `signal` y devolución tipada de `results`.
- Añadir `processProject`, `getProjectImageContent`/`getProjectResult` (con `authenticatedBlob`), `exportProject`.

---

## 4. Plan de ejecución por fases

Orden pensado para que cada fase deje el sistema usable y verificable. Rama sugerida: `feat/modal-y-ingesta-multiarchivo` a partir de `feat/fast-analysis-multi-image`.

### Fase 0 — Línea base y reproducción (1 sesión corta)

- [ ] Levantar el stack (Docker Compose según `AGENTS.md`), aplicar migraciones, crear usuario admin.
- [ ] Ejecutar y registrar la línea base: `pytest`, `ruff check`, `ruff format --check`, `mypy app`, `npm run typecheck`, `npm test`.
- [ ] **Reproducir** y anotar con evidencia (log/captura): A2 (crear desde Dashboard), B1 (subir dos veces el mismo `1.png`; subir el mismo archivo en dos proyectos), B2 (archivo sin extensión y `.WEBP`), B4 (lote grande con timeout), C1/C2 (proyecto fast: subir y ver adónde redirige).
- [ ] Leer `\d images` para fijar los nombres de constraint/índice (3.7).
- **Criterio de salida:** cada hallazgo marcado "hipótesis" queda confirmado o descartado.

### Fase 1 — Correcciones críticas de backend (B1, B5, B7, 3.7)

Archivos: `modules/images/models.py`, `alembic/versions/0008_*.py` (nuevo), `modules/images/repositories.py`, `api/routes/projects.py`.

- [ ] Migración `0008`: unicidad `(project_id, hash_sha256)`.
- [ ] Reemplazar la comparación `str == UUID`; deduplicar por proyecto y dentro del lote.
- [ ] Reemplazar el `dict` por nombre por una lista de objetos con orden y desempate por llegada; nueva `natural_sort_key` (3.5).
- [ ] Inserción atómica + `rollback` y limpieza de archivos ante fallo; mapear `IntegrityError` a resultado por archivo; dejar de devolver `str(exc)`.
- **Pruebas (nuevas):** duplicado en mismo lote / mismo proyecto / otro proyecto; nombres repetidos; fallo a mitad de lote no deja filas ni archivos huérfanos; migración arriba/abajo; orden natural (incluye `a1`/`a1b`, mayúsculas, unicode).
- **Criterio de salida:** subir la misma imagen dos veces y en dos proyectos ya no produce 500.

### Fase 2 — Pipeline de ingesta y validación por contenido (B2, B3, B5, B6, B9)

Archivos: `modules/ingest/*` (nuevo), `api/routes/projects.py`, `api/routes/pages.py`, `core/config.py`, `infrastructure/storage/service.py`, `docs/contratos/*`.

- [ ] Servicio de ingesta (3.3): streaming a disco, detección por Pillow/firmas, metadatos reales, extensión por formato, límites configurables.
- [ ] Nuevo contrato de respuesta (3.6); DTO sin rutas del servidor (B9); endpoints de contenido (3.8).
- [ ] `/pages` (modo Completo) usa el mismo servicio de validación.
- [ ] Documentar `/images`, `/process` y los nuevos endpoints en `docs/contratos/api-endpoints.md` y el esquema en `dto-schemas.md`.
- **Pruebas:** archivos sin extensión, con extensión errónea (PNG renombrado `.jpg`), `.WEBP` en mayúsculas, nombre con espacios/unicode/muy largo, archivo falso con extensión de imagen, imagen corrupta, imagen demasiado grande en píxeles, tamaño excedido; pruebas de ruta HTTP con `TestClient`/`AsyncClient`.
- **Criterio de salida:** `1.png`, `hola.webp`, `1` (sin extensión, contenido PNG) y `Capítulo final.JPG` se aceptan y ordenan; contenido no imagen se rechaza con código estable.

### Fase 3 — Soporte de ZIP (B8)

Archivos: `modules/ingest/archive.py` (nuevo), `core/config.py`, pruebas.

- [ ] Extracción segura (3.4): nombres saneados, tope durante la lectura, ignorados, cifrados, anidados, RAR/7z.
- [ ] Orden natural por ruta relativa; resultados por entrada.
- [ ] Regla del modo Completo (3.4, opción elegida).
- **Pruebas (con ZIP generados en el test):** carpetas con nombres repetidos; `__MACOSX`; ruta `../../evil.png` (zip-slip) no escribe fuera; bomba de compresión; demasiadas entradas; entrada cifrada; ZIP vacío; ZIP con mezcla válida/ inválida; `.cbz`; nombres cp437 y UTF-8.
- **Criterio de salida:** un ZIP de 30 páginas se extrae, se ordena y crea 30 imágenes `pending` en una sola petición, sin escribir fuera del directorio de almacenamiento.

### Fase 4 — Etapas y cola del modo Rápido (C1, C2, C3)

Archivos: `api/routes/projects.py`, `modules/projects/*`, `workers/tasks/colorization_tasks.py`, `ProjectLayout.tsx`, `pages/stages/FastColorizeStage.tsx` (nuevo), `ExportStage.tsx`, `client.ts`.

- [ ] `stage_order_for(project)` y su uso en transición, progreso y listados; `stage_order` en las respuestas.
- [ ] Stepper y guarda de ruta guiados por `stage_order`.
- [ ] `FastColorizeStage` (3.8): cola visible, selección de modelo, "Iniciar cola", polling, reintento de fallidas, resultado por imagen, exportación ZIP.
- [ ] Bloqueo de doble encolado (`409`); confirmar y documentar la cola/worker (C3).
- **Pruebas:** transiciones fast válidas/ inválidas; progreso por modo; (frontend) renderizado del stepper por modo y de la cola con estados.
- **Criterio de salida:** flujo fast completo en local: crear (Rápido) → subir lote → ver cola → iniciar → ver resultados → exportar.

### Fase 5 — Modal y creación unificada (A1–A5)

Archivos: `components/Modal.tsx`, `components/NewProjectModal.tsx`, hook compartido, `Projects.tsx`, `Dashboard.tsx`, `Layout.tsx`, `index.css`.

- [ ] Implementar `Modal` y `NewProjectModal` (3.2) con accesibilidad y animaciones.
- [ ] Reemplazar el formulario de `Projects` y de `Dashboard` por el flujo compartido (A1, A2); unificar los botones "Nuevo proyecto" (A3).
- [ ] Reutilizar `projectCover` y `stageLabel` compartidos (A5); migrar el modal de borrado (A4).
- **Pruebas (Vitest + Testing Library):** el formulario **no** muestra radios; el botón abre el modal; no se llama a la API hasta confirmar; nombre vacío no abre el modal; Esc/Cancelar no crea; elegir modo y confirmar llama con el `processing_mode` correcto; error de nombre duplicado vuelve al formulario con mensaje; foco devuelto al botón. Actualizar `Projects.test.tsx` y añadir `Dashboard.test.tsx`.
- **Criterio de salida:** crear desde Dashboard y desde Projects funciona en ambos modos y navega a la subida.

### Fase 6 — Frontend de subida (B3, B4, B8)

Archivos: `Upload.tsx`, `client.ts`.

- [ ] Zona de arrastrar/soltar, `accept` ampliado, sin validación por `File.type`.
- [ ] XHR con progreso real y cancelación; tandas; sin el timeout de 15 s.
- [ ] Resultados por `index`/`path`; resumen "N subidas, M omitidas, K con error" con motivos.
- **Pruebas:** nombres repetidos, ZIP, lote parcial, error de red; sin dependencia de `File.type`.
- **Criterio de salida:** subir 20 imágenes con nombres arbitrarios y un ZIP muestra progreso real y estados correctos por archivo.

### Fase 7 — Calidad y cierre

- [ ] E2E (Playwright): crear proyecto (modal) → subir lote con nombres mixtos → subir ZIP → iniciar cola → ver resultados. Actualizar los specs que usan el formulario antiguo (`diag-crear-proyecto`, `e2e-*`).
- [ ] `ruff check`, `ruff format --check`, `mypy app --explicit-package-bases --ignore-missing-imports`, `pytest`, `npm run typecheck`, `npm test`, `npm run build`, `docker compose config` (lo que corre la CI de `AGENTS.md`).
- [ ] Verificar `test_dependencies.py`: **este plan no requiere dependencias nuevas** (`zipfile` es biblioteca estándar; `Pillow` y `filetype` ya están). Si se añade alguna, editar `requirements.txt` y `pyproject.toml` a la vez con versiones fijadas (`==`).
- [ ] Actualizar `docs/modes.md`, `docs/current_architecture.md`, `docs/progress_log.md` y las notas del `README`.
- [ ] Commits con Conventional Commits, sin `Co-Authored-By` ni atribución de IA (regla de `AGENTS.md`).

---

## 5. Matriz de pruebas de aceptación (resumen)

| Caso | Esperado |
|------|----------|
| Crear proyecto → modal aparece al pulsar "Crear proyecto" | Sí; no hay selector de modo antes |
| Crear desde Dashboard | Funciona (hoy falla con 400) |
| Subir `1.png`, `hola.webp`, `Capítulo final.JPG`, archivo `1` sin extensión | Todos aceptados si el contenido es imagen |
| Subir dos veces la misma imagen | La segunda se omite como `duplicate`, sin 500 |
| Misma imagen en otro proyecto | Permitida |
| Dos archivos con el mismo nombre en un lote/ZIP | Ambos guardados con `orden` distinto |
| ZIP con carpetas, `__MACOSX` y archivos no imagen | Imágenes extraídas en orden; resto `skipped` con motivo |
| ZIP con `../../x.png` | Sin escritura fuera del almacenamiento |
| ZIP bomba / demasiadas entradas / cifrado | Rechazo controlado con código estable |
| Lote > 15 s de subida | No hay timeout; progreso real |
| Proyecto fast tras subir | Llega a Colorización con cola visible; "Iniciar cola" encola |
| Contenido no imagen renombrado a `.png` | Rechazado por contenido |

---

## 6. Riesgos y notas

- **Migración `0008`** toca una restricción en una tabla con datos: probar en una copia, con `upgrade` y `downgrade`.
- **Límites de multipart de Starlette** (p. ej. número máximo de archivos por petición): verificar los valores de la versión instalada y, si hace falta, subir por tandas desde el cliente (ya previsto en 3.9).
- **Memoria y disco:** extraer el ZIP en un directorio temporal por petición y limpiarlo en `finally`; considerar el espacio libre antes de extraer.
- **Cola y concurrencia:** `process_fast_project` procesa una imagen a la vez; si se encolan varios proyectos fast, se serializan. Aceptable; documentarlo en la UI.
- **Compatibilidad de la respuesta de `/images`:** se mantienen `stored`/`errors`/`stored_count`/`error_count`; los consumidores actuales siguen funcionando.
- **Alcance excluido:** varias páginas por proyecto Completo (3.4-c), RAR/7z, procesamiento paralelo en GPU, edición de máscaras en modo Rápido.

## 7. Decisiones que necesito de ti

1. **Terminología (3.1):** ¿"Rápido = sencillo" y "Completo = paso a paso" son los textos correctos para el modal?
2. **ZIP en modo Completo (3.4):** ¿opción (a) una sola imagen, (b) un proyecto por imagen, o (c) multipágina?
3. **Botones "+ Nuevo proyecto" (3.2):** ¿llevan a `/projects` con foco en el nombre o abren un modal de dos pasos?
4. **Formatos (3.3):** ¿solo PNG/JPEG/WebP, o también BMP/TIFF/GIF?
5. **Auto-inicio de la cola (3.8):** ¿manual con "Iniciar cola" (propuesto) o automático al terminar de subir?
6. **Orden de nombres sin número (3.5):** ¿antes (como hoy) o después de los numerados?

Si no hay preferencia, la ejecución puede avanzar con las opciones marcadas como recomendadas.
