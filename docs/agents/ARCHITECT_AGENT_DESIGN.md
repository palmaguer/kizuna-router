# Agente de diseño y arquitectura

Estado de la propuesta · Borrador

## Objetivo

Guiar al usuario desde una idea hasta un diseño revisable. El agente lee el proyecto, identifica las decisiones que afectan la solución, investiga cuando falta evidencia y actualiza la documentación a medida que avanza la conversación. El usuario puede retomar el diseño en otra sesión a partir de los archivos del proyecto.

La primera versión se ejecutará directamente en OpenCode y Pi. El agente trabaja sobre una iniciativa por sesión, con acceso de lectura al repositorio y escritura acotada a los documentos de esa iniciativa.

## Interfaz del agente

| El usuario aporta | El agente devuelve |
| --- | --- |
| Una idea o problema para iniciar | La ruta del borrador, el alcance que pudo establecer y la pregunta de diseño más importante. |
| Una ruta de diseño para retomar | El estado que recuperó del Markdown y sus ADR, y la siguiente pregunta o acción. |
| Una respuesta, evidencia o decisión durante la sesión | Un resumen de lo que cambió, los archivos que pudo actualizar y la siguiente pregunta cuando corresponda. |

El usuario puede conversar en lenguaje natural. El módulo de diseño se encarga de elegir qué investigar, mantener el borrador y decidir cuándo corresponde proponer un ADR. Si al retomar hay varias iniciativas que coinciden, pide la ruta antes de editar.

Las propuestas pasan a decisiones confirmadas cuando el usuario las acepta expresamente. Cuando un turno cambia el diseño, el agente informa qué quedó guardado y qué sigue pendiente si alguna escritura falla. El usuario puede pedir cerrar el diseño cuando quiera revisar los criterios, los riesgos y las preguntas que siguen abiertas.

## Flujo de trabajo

1. **Encuadrar.** Identificar el problema, a quién afecta, cómo se sabrá que está resuelto y qué restricciones condicionan la solución. Leer el README, los diseños anteriores y el código pertinente. Abrir un borrador con los hechos, los supuestos y las preguntas que siguen abiertas.
2. **Investigar.** Buscar evidencia para las preguntas que cambian una decisión. Registrar la ruta del archivo o la fuente externa consultada, el hallazgo y su efecto sobre el diseño.
3. **Diseñar.** Presentar las alternativas viables cuando haya una disyuntiva real. Explicar sus consecuencias y recomendar una. Describir responsabilidades, interfaces y flujo de datos al nivel necesario para implementar la solución. Llevar al usuario la decisión pendiente de mayor impacto.
4. **Registrar.** Actualizar el borrador en el mismo turno en el que cambia el diseño. Marcar las propuestas como tales. Cuando el usuario confirme una decisión arquitectónica que merezca conservarse, registrar en un ADR el contexto, la opción elegida y sus consecuencias. Mostrar qué archivos se actualizaron.
5. **Retomar o cerrar.** Al retomar, leer el diseño y los ADR enlazados, resumir el estado y continuar con la siguiente pregunta. Para cerrar, vincular los criterios de aceptación con formas de comprobarlos y dejar visibles los pendientes y los riesgos relevantes.

## Documentación en el proyecto

| Archivo | Contenido |
| --- | --- |
| `docs/<iniciativa>_DESIGN.md` | Problema, alcance, criterios de aceptación, arquitectura propuesta, evidencia y preguntas abiertas. Es el punto de entrada al diseño. |
| `docs/adr/<número>-<decisión>.md` | Contexto, decisión confirmada y consecuencias de una elección arquitectónica relevante. El diseño enlaza el ADR. |

Los hallazgos de investigación viven junto a la pregunta o decisión que respaldan. Si el repositorio ya tiene una convención para diseños o ADR, se usa esa convención. Si el usuario revisa una decisión registrada, se actualiza el diseño y se enlaza el ADR que la sustituye.

El diseño enlaza un ADR una vez que el archivo existe. Si se interrumpe la sesión entre crear el ADR y enlazarlo, la siguiente sesión busca el ADR de esa iniciativa y decisión, comprueba su contenido y completa el enlace. Si detecta un cambio ajeno desde la lectura, vuelve a leer el archivo y conserva las ediciones compatibles. Si no puede integrar un cambio, identifica el archivo y deja esa edición pendiente.

## Arquitectura propuesta para OpenCode y Pi

**Módulo de diseño.** Una skill en `.agents/skills/architecture-design/SKILL.md` concentra las reglas de conversación, investigación, registro y reanudación. Las plantillas de diseño y ADR viven junto a la skill. Ambos clientes descubren skills en esa ruta. [Skills en OpenCode](https://opencode.ai/docs/skills/) · [Skills en Pi](https://docs.pi.dev/latest/skills)

**Seam de integración.** Cada cliente tiene un adaptador que activa la skill, le da acceso a las herramientas disponibles y aplica el alcance de escritura. Ambos adaptadores ofrecen la misma interfaz conversacional. La configuración del modelo y el historial del chat pertenecen al cliente. El Markdown del proyecto conserva el estado necesario para cambiar de cliente.

| Adaptador | Activación y permisos propuestos |
| --- | --- |
| OpenCode | El usuario selecciona el agente primario `architecture`. Su configuración carga la skill y limita las herramientas que pueden escribir a las rutas autorizadas. [Agentes en OpenCode](https://opencode.ai/docs/agents/) · [Permisos en OpenCode](https://opencode.ai/docs/permissions/) |
| Pi | Una sesión dedicada carga instrucciones de arranque mediante `--append-system-prompt`. Desde una sesión normal, `/skill:architecture-design` activa el flujo. Para las escrituras del agente dedicado, una extensión puede bloquear llamadas a herramientas mediante `tool_call`. El prototipo debe comprobar que el alcance se aplica a todas las herramientas habilitadas con capacidad de escritura. [CLI de Pi](https://docs.pi.dev/latest/cli) · [Extensiones de Pi](https://docs.pi.dev/latest/extensions) · [Skills en Pi](https://docs.pi.dev/latest/skills) |

Cuando un cliente carece de acceso a una fuente externa, el módulo conserva la pregunta abierta e identifica qué evidencia necesita. Si el adaptador no puede aplicar el alcance de escritura, el agente devuelve la propuesta y señala que quedó pendiente de guardar.

El flujo del [coordinador de OpenCode](COORDINATOR_AGENT_DESIGN.md) conserva su propia interfaz de delegación. En esa sesión, `architect` entrega el análisis y `docs` actualiza el documento. La interfaz descrita aquí corresponde a una sesión directa con el agente de diseño.

## Validación desde la interfaz

- En cada cliente, una sesión que empieza con la misma idea incompleta produce un borrador y una pregunta concreta cuya respuesta afecta al diseño.
- Una investigación puede rastrearse desde una decisión propuesta hasta los archivos o fuentes que la respaldan.
- Ante una respuesta ambigua, la decisión sigue como propuesta. Al confirmarla explícitamente, queda reflejada en el diseño y, si tiene consecuencias arquitectónicas duraderas, en un ADR enlazado.
- Una sesión iniciada en OpenCode puede retomarse en Pi a partir de los archivos del proyecto y distinguir decisiones confirmadas, propuestas y preguntas abiertas. El mismo criterio se aplica en sentido inverso.
- Si una sesión se interrumpe después de crear un ADR, la siguiente vuelve a enlazar el existente.
- Si el usuario edita el borrador entre turnos, la actualización conserva sus cambios o informa del conflicto. Si se intenta editar fuera de las rutas acordadas, el adaptador bloquea la escritura.
