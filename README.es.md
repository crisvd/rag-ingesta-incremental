# rag-ingesta-incremental — Ingesta incremental y a prueba de caídas para un índice RAG: re-embeber solo lo que cambió, no servir nunca lo borrado, y cambiar de modelo de embeddings sin corte

🇬🇧 Documentación completa en inglés: [README.md](README.md)

La mayoría de las demos de RAG indexan una carpeta una vez. En producción el corpus cambia todos los días y "re-embeber todo cada noche" es caro, lento y, peor, incorrecto de formas sutiles: un documento borrado se sigue recuperando hasta la próxima reconstrucción, una caída a medias deja el índice a medio actualizar, y cambiar el modelo de embeddings implica corte o un índice mezclado con vectores incompatibles. Este proyecto es la **disciplina de ingesta** alrededor de un índice vectorial, con cada afirmación medida.

## Cómo funciona

* **Chunks direccionados por contenido:** el id de un chunk es el hash de su texto. Editar un párrafo re-embebe un chunk; insertar un párrafo al inicio (que desplaza todas las posiciones) re-embebe uno; renombrar un archivo no re-embebe nada; el mismo párrafo en 300 documentos se embebe una vez.
* **Lápidas (tombstones):** borrar elimina el texto, los chunks (en *todas* las generaciones) y los embeddings, y deja una lápida sin contenido con su `lsn`, para que un evento antiguo que llega tarde no lo resucite. Un test verifica que el texto ni siquiera queda en el archivo de la base.
* **Cambio de modelo azul/verde:** `rebuild --embedder X` construye una *generación nueva* junto a la que sirve, la verifica y cambia de forma atómica. La anterior se conserva para `rollback`, que primero la pone al día (con su propio modelo) para que nunca sirva contenido viejo o borrado.
* **Seguridad ante caídas:** los embeddings se *preparan* y confirman por lotes; el intercambio es una sola transacción; el trabajo se deriva de "documentos vs índice", no de "qué cambió", así que una caída en cualquier punto deja un índice consistente y reejecutar converge. Probado con fallas en 5 puntos y con una muerte real del proceso (`os._exit(137)`).
* **ACL por documento en la recuperación:** denegar por defecto (sin tenant, solo documentos públicos). Cambiar solo el ACL cuesta 0 embeddings y rige de inmediato. Un archivo que abre con `---` y no lo cierra, o con `acl` vacío, detiene la sincronización con un error en vez de quedar como público.
* **Fuentes:** carpeta de `.md`/`.txt` (diferencia contra el estado) y feed JSONL estilo CDC `{op, id, ts, lsn, doc}`, con `lsn` por documento (reproducir, duplicar o desordenar eventos no retrocede nada).

## Resultados medidos (300 documentos sintéticos, 2.544 chunks, 2.245 únicos)

| Escenario | Incremental | Reconstrucción total | Ahorro |
|-----------|------------:|---------------------:|-------:|
| nada cambió | 0 | 2.245 | 100% |
| 1 párrafo reescrito en 10 docs | **10** | 2.245 | 99,6% |
| párrafo nuevo al inicio de 30 docs | **30** | 2.275 | 98,7% |
| 15 docs borrados | 0 | 2.129 | 100% |
| 20 docs renombrados | 0 | 2.245 | 100% |
| ACL cambiado en 10 docs | 0 | 2.245 | 100% |
| **150 docs reescritos por completo** | **1.145** | 2.246 | **49%** |
| **cambio de modelo de embeddings** | **2.245** | 2.245 | **0%** |

En todos los casos el índice final es **idéntico** al de una reconstrucción total (mismas filas, ACL y bytes de vectores) y devuelve **el mismo top-5** en 40 combinaciones consulta × tenant; 0 respuestas obsoletas. La ingesta incremental ahorra exactamente tanto como locales sean las ediciones; y cambiar de modelo no ahorra nada (cambian todos los vectores): lo que se gana es un cambio atómico y reversible, con un rollback de 0 embeddings.

## Lo que NO se afirma

* **Calidad de recuperación:** el embedder por defecto es de *hashing* determinista (no semántico), elegido para medir costo y equivalencia de forma exacta, gratis y sin conexión.
* **Costo real en dinero:** se cuentan embeddings y caracteres; convertirlos requiere el precio y el tokenizador de un proveedor.
* **Ollama:** el adaptador existe pero **nunca se ejecutó** (ni por el autor ni en CI).
* **Escala:** 300 documentos en una máquina; la búsqueda es un barrido exacto en Python puro, sin índice aproximado.
* **Sin solapamiento entre chunks:** es lo que vuelve locales las ediciones; con solapamiento o contexto, el ahorro baja.
* **Un solo escritor** a la vez; borrar significa borrado de *este* sistema (copias de respaldo y de origen quedan fuera).

## Uso

```bash
python -m ragsync --db idx.db sync --folder ./docs
python -m ragsync --db idx.db query "plazo de reembolso" --tenant finance
python -m ragsync --db idx.db verify --full
python -m ragsync --db idx.db rebuild --embedder hash-v2   # y luego: rollback
python -m unittest discover -s tests                        # 64 tests, solo biblioteca estándar
```

Documentos: [RUNBOOK](docs/RUNBOOK.md) · [DECISIONS](docs/DECISIONS.md) · [AI-USAGE](AI-USAGE.md).
