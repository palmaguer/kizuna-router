# Agente de diseño y arquitectura

Estado de la propuesta · Borrador

## Objetivo

Guiar al usuario desde una idea hasta un diseño revisable. El agente lee el proyecto, identifica las decisiones que afectan la solución, investiga cuando falta evidencia y actualiza la documentación a medida que avanza la conversación. El usuario puede retomar el diseño en otra sesión a partir de los archivos del proyecto.

La primera versión se ejecutará directamente en OpenCode y Pi. El agente trabaja sobre una iniciativa por sesión, con acceso de lectura al repositorio y escritura acotada a los documentos de esa iniciativa.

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

## Arquitectura propuesta para OpenCode y Pi

**Flujo compartido.** Una skill en `.agents/skills/architecture-design/SKILL.md` define el flujo de conversación, cuándo investigar, cómo registrar una decisión y cómo retomar una iniciativa. Las plantillas de diseño y ADR viven junto a la skill. Ambos clientes descubren skills en esa ruta. [Skills en OpenCode](https://opencode.ai/docs/skills/) · [Skills en Pi](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/skills.md)

**OpenCode.** Un agente primario seleccionable llamado `architecture` carga la skill compartida. Sus permisos acotan la edición a las rutas de documentación autorizadas y restringen los comandos que puedan escribir por fuera de esas rutas. [Agentes en OpenCode](https://opencode.ai/docs/agents/) · [Permisos en OpenCode](https://opencode.ai/docs/permissions/)

**Pi.** El usuario inicia el mismo flujo con `/skill:architecture-design`. La skill define el comportamiento. La aplicación técnica del alcance de escritura se validará en Pi durante el prototipo. Si la configuración de herramientas resulta insuficiente, evaluar una extensión antes de habilitar la edición directa en ese cliente. [Skills en Pi](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/skills.md)

**Investigación y continuidad.** El agente usa la lectura y búsqueda de cada cliente. Si el cliente tiene acceso a fuentes externas, puede consultarlas y registrar sus enlaces. Si falta acceso, deja la pregunta abierta con la evidencia que falta. Si un documento cambió desde la última lectura, lo vuelve a leer y ajusta la edición. El estado duradero se guarda en los Markdown del repositorio.

El primer prototipo debe comprobar la activación en ambos clientes, la actualización del diseño durante una sesión y la reanudación desde el otro cliente. El diseño propone instrucciones y configuración de los clientes como punto de partida.

## Criterios para validar el primer flujo

- Una sesión que empieza con una idea incompleta produce un borrador y una pregunta concreta cuya respuesta afecta al diseño.
- Una investigación puede rastrearse desde una decisión propuesta hasta los archivos o fuentes que la respaldan.
- Una decisión confirmada queda reflejada en el diseño y, si tiene consecuencias arquitectónicas duraderas, en un ADR enlazado.
- Una sesión iniciada en OpenCode puede retomarse en Pi a partir de los archivos del proyecto y distinguir decisiones confirmadas, propuestas y preguntas abiertas. El mismo criterio se aplica en sentido inverso.
- Una edición respeta las rutas acordadas y preserva el trabajo que el usuario haya hecho en el documento.
