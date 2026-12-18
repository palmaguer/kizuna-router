# Avalanche · Barret, coordinador de OpenCode

Estado · Primera versión implementada en la [configuración de Avalanche](../../internal/avalanche/opencode.json), compartida entre OpenCode directo y el adaptador de Kizuna.

## Responsabilidades

Avalanche reúne un agente principal y cuatro especialistas. Barret lleva la conversación, aclara el objetivo con el usuario, organiza el trabajo, asigna paquetes y sintetiza los resultados. Los nombres del equipo están inspirados en el reparto de *Final Fantasy VII Remake Intergrade*. [Square Enix](https://www.square-enix-games.com/en_US/home/final-fantasy-vii-remake-intergrade-available-now)

| Agente | ID en OpenCode | Rol de Kizuna | Encargo |
| --- | --- | --- | --- |
| **Barret** | `barret` | `coordinator` | Mantener el plan, delegar y comunicar el avance. |
| **Red XIII** | `red-xiii` | `architect` | Investigar y diseñar funcionalidades, módulos o la arquitectura general. Devolver propuestas, preguntas y referencias. |
| **Cloud** | `cloud` | `developer` | Implementar el paquete asignado y reportar los cambios y pendientes. |
| **Tifa** | `tifa` | `qa` | Ejecutar las comprobaciones habilitadas y reportar evidencia, fallos y checks pendientes. |
| **Aerith** | `aerith` | `docs` | Actualizar la documentación y marcar el checkbox cuando la tarea cumpla sus criterios de cierre. |

La delegación en OpenCode usa el ID del agente. Las rutas y comandos de Kizuna conservan los identificadores de rol de la tabla. El prompt de `kizuna task run coordinator` sigue perteneciendo al flujo de propuestas JSON de la CLI. [Adaptador de OpenCode](../OPENCODE_ADAPTER.md)

## Interfaz de Barret

| Petición del usuario | Resultado visible |
| --- | --- |
| Diseñar o revisar una propuesta | Análisis con referencias y decisiones que requieren respuesta. Si se pide un documento, Barret enlaza el diseño guardado en el proyecto. |
| Implementar instrucciones del chat o de un Markdown | Ruta del plan, avance por tarea, evidencia de verificación y bloqueos que requieren intervención. |
| Retomar una iniciativa, con la ruta del plan si la conoce | Plan recuperado, evidencia de lo que ya quedó hecho y siguiente paso. Si hay varios planes que coinciden, Barret pide elegir uno. |

El módulo de coordinación decide cómo dividir el encargo, a qué especialista asignar cada parte y cuándo avanzar según los informes y las dependencias. El usuario expresa el resultado que necesita y conserva las decisiones de alcance. El plan registra el estado que otra sesión necesita para continuar.

## Decisiones confirmadas

- Una petición explícita de implementar un Markdown o unas instrucciones autoriza la delegación en cuanto el alcance esté claro. El coordinador procede sin pedir una segunda aprobación del plan. Una petición de diseño o revisión autoriza el trabajo correspondiente. Si falta una decisión que cambie el alcance, el coordinador pregunta antes de delegar el paquete afectado.
- El prompt de Barret establece un máximo de un subagente activo por sesión principal. Barret termina su turno después de despachar y continúa cuando recibe el informe correspondiente.
- `qa` puede ejecutar las comprobaciones habilitadas y autorizadas para el proyecto. Si falta un medio autorizado para una comprobación, registra que sigue pendiente. [Permisos y puente del adaptador](../OPENCODE_ADAPTER.md)
- Todo encargo de implementación tiene un plan de ejecución visible en el proyecto, con información suficiente para retomar el trabajo desde otra sesión después de una interrupción. El coordinador guarda el plan antes de la primera delegación de implementación y lo mantiene al día. Al final de cada tarea, encarga a `docs` documentar el cambio y marcar su checkbox.
- `coordinator` puede crear y actualizar planes en las rutas de planes del proyecto. `docs` puede editar esos planes y los archivos Markdown de las rutas de documentación configuradas para el proyecto.
- Si el usuario entrega un Markdown que ya es un plan editable, el coordinador reutiliza su checklist. Si entrega una especificación o un documento de referencia, crea un plan enlazado.
- Para retomar sin una ruta explícita, el coordinador selecciona el único plan abierto que coincida con el encargo. Si encuentra varios candidatos, pide al usuario que elija antes de despachar.
- Si falla o queda pendiente un check requerido, la tarea conserva el checkbox abierto y el plan registra el motivo. El coordinador puede avanzar con las tareas independientes que estén listas.
- Si QA detecta un fallo reproducible y la corrección está dentro del alcance autorizado, el coordinador delega la corrección a `developer` y vuelve a encargar la verificación a `qa`. Si el mismo fallo persiste sin evidencia nueva o aparece una decisión que corresponde al usuario, registra el bloqueo.
- Si el usuario pide un diseño escrito, `architect` devuelve el análisis, el coordinador lleva la conversación y `docs` guarda el diseño en una ruta autorizada, con las decisiones confirmadas y las preguntas abiertas. [Diseño del agente de arquitectura](ARCHITECT_AGENT_DESIGN.md)

## Plan de implementación

Cada checkbox representa una tarea visible para el usuario. Una tarea puede requerir varios paquetes de trabajo, por ejemplo diseño, implementación, QA y documentación. El coordinador pasa a cada especialista la ruta del plan y la tarea que le corresponde, junto con la evidencia necesaria de los paquetes anteriores.

Si la orden llega en el chat, el coordinador registra los pasos y criterios del usuario en el plan. Si necesita análisis técnico, puede encargarlo a `architect` e incorporar al plan los hallazgos pertinentes. Si la orden remite a un Markdown, el plan mantiene un enlace al archivo y a las secciones relevantes. La configuración incluida autoriza a Barret a editar `docs/plans/*.md` y su prompt indica usar `docs/plans/<iniciativa>.md` para un plan nuevo.

## Registro y reanudación

El prompt de Barret le indica guardar en el plan el objetivo, la fuente de las instrucciones y las decisiones que condicionan la implementación. Cada tarea tiene un identificador estable, criterios de aceptación y sus dependencias cuando las haya. Barret registra el rol pendiente y el siguiente paso antes de delegar. La tabla describe cómo interpretar esas anotaciones al retomar.

| Estado observado | Próximo paso |
| --- | --- |
| Despacho por confirmar | Barret registra el paquete antes de lanzar la sesión hija. Si se interrumpe entre ese registro y la recepción del identificador de sesión, comprueba si el despacho llegó a iniciarse antes de volver a delegar. |
| Sesión hija activa | Barret registra el identificador si está disponible y termina el turno tras despachar. Continúa cuando el evento `<background-result kind="subagent">` correspondiente trae el informe. |
| Ejecución terminada | Barret contrasta el informe y el estado del proyecto con los criterios del paquete. Registra la evidencia disponible y delega el siguiente paso pendiente. |
| Ejecución incierta | Barret registra qué falta comprobar y mantiene el despacho en pausa hasta aclarar si sigue activa. El usuario ve qué impide continuar. |

El checkbox se reserva para el cierre de la tarea completa. Si hay cambios de código y falta QA, Barret reanuda desde QA cuando haya confirmado que terminó la ejecución anterior. Los cambios de documentación y el checkbox se comprueban leyendo los archivos del proyecto.

`kizuna opencode` usa un directorio temporal para el estado de OpenCode y lo elimina al salir normalmente. Tras un nuevo arranque puede faltar el historial de las sesiones hijas. El plan y los archivos del proyecto deben bastar para reconstruir el siguiente paso cuando la ejecución anterior haya terminado. [Lanzador de Kizuna](../../internal/kizuna/clients.go)

Ejemplo de registro después de una interrupción entre implementación y QA.

```markdown
# Exportación CSV

Fuente: [SPEC.md](../SPEC.md#exportación-csv)

- [ ] T1. Añadir la exportación CSV.
  - Aceptación: la exportación conserva el encabezado y escapa comas y comillas.
  - Implementación: `developer` informó cambios en `internal/export/csv.go`.
  - Próximo paso: `qa` ejecuta el check autorizado `csv-export`.
- [ ] T2. Añadir filtros por fecha a la exportación.
  - Depende de T1.
```

Al retomar, el coordinador comprueba que el cambio de T1 sigue presente y delega el check a `qa`. Con los checks requeridos satisfechos, `docs` documenta el cambio y marca T1. Si ocurre un fallo entre la edición de la documentación y la del checkbox, la tarea sigue abierta. Al reintentar, `docs` lee el estado actual, completa lo pendiente y preserva los cambios que ya se hicieron.

## Flujo de trabajo

1. Ante una petición de diseño, el coordinador encarga a `architect` el análisis inicial y presenta al usuario las decisiones que requieren su participación. Una petición de diseño mantiene el flujo en esa fase.
2. Si el usuario adjunta un Markdown o da instrucciones en el chat, el coordinador extrae los entregables y criterios, identifica qué decisiones bloquean el avance y divide el trabajo por resultado verificable. Conserva la ruta y las secciones relevantes del Markdown como referencias. El alcance autorizado depende de lo que pide el usuario.
3. Barret encarga el siguiente paquete listo y registra el resultado comprobado en el plan. Si el informe llega incompleto, pide al especialista la evidencia que falta antes de dar el paquete por completado. Si termina bloqueado, registra el motivo y puede avanzar con un paquete independiente que ya esté autorizado.

Por ejemplo, si `SPEC.md` pide implementar una exportación y deja abierto su formato, `architect` resuelve o eleva esa decisión. `developer` recibe el formato resuelto y los criterios de la exportación. `qa` verifica la implementación contra esos criterios y `docs` describe el comportamiento acordado. Si el usuario solo pidió revisar la propuesta, el coordinador sintetiza el informe de `architect`.

## Concurrencia

La instalación local es OpenCode 2.5.1. La herramienta `subagent` abre sesiones hijas en segundo plano. El esquema público consultado carece de un ajuste documentado para limitar sus ejecuciones simultáneas. Las sesiones hijas tienen contextos separados y trabajan sobre el mismo checkout por defecto. [Agentes de OpenCode](https://opencode.ai/docs/agents/) · [Esquema de configuración](https://opencode.ai/config.json) · [Herramientas de OpenCode](https://opencode.ai/docs/tools/)

El límite de un hijo se aplica mediante el prompt del coordinador. Las reglas de OpenCode limitan los IDs que Barret puede invocar. Un límite de concurrencia garantizado por el runtime requeriría reservar un cupo antes de cada despacho y liberarlo al terminar o cancelar.

## Implementación en OpenCode

El **seam de delegación** está en el encargo y el informe del especialista. Barret envía un encargo autocontenido con el rol, el objetivo, el alcance, los criterios de aceptación, la ruta y tarea del plan cuando existan, y las referencias y resultados previos necesarios. El especialista devuelve el estado, el resultado, la evidencia con referencias y los bloqueos o decisiones pendientes. Barret usa ese informe para decidir qué puede avanzar. Una aclaración del mismo paquete puede continuar en la sesión que lo ejecutó.

OpenCode ejecuta esa delegación mediante `subagent` tanto en uso directo como con Kizuna. La configuración compartida mantiene el comportamiento de Avalanche en ambos modos. El adaptador de Kizuna añade el enrutamiento de modelos y el puente opcional de QA. [Herramienta `subagent`](https://opencode.ai/docs/tools/#subagent)

1. **Una definición compartida.** Avalanche se distribuye como una [configuración JSON compartida](../../internal/avalanche/opencode.json) nativa de OpenCode V2 con `default_agent: "barret"` y cinco entradas en `agents`. Cada perfil define `description`, `mode`, `system` y `permissions`. Barret usa `primary`. Red XIII, Cloud, Tifa y Aerith usan `subagent`. Los prompts reciben rutas y criterios del encargo y pueden funcionar con cualquier proveedor configurado que admita las herramientas requeridas. La definición compartida deja la selección de modelos a la configuración de cada modo. [Agentes de OpenCode](https://opencode.ai/docs/agents/)
2. **Delegación nativa.** Barret invoca `subagent` con el ID de la tabla y un encargo autocontenido. Cada paquete nuevo recibe una sesión hija. Las reglas `subagent` de Barret permiten lanzar los cuatro perfiles de Avalanche. Los especialistas devuelven su informe a Barret, que lo registra en el plan y decide el paso siguiente. [Herramienta `subagent`](https://opencode.ai/docs/tools/#subagent)
3. **Permisos por agente.** Barret puede editar `docs/plans/*.md`. Aerith puede editar `docs/*.md`, `docs/plans/*.md` y `README.md`. Red XIII y Tifa disponen de herramientas de lectura y búsqueda en la configuración base. Cloud dispone del permiso `edit` con recurso `*` y su prompt le indica ceñirse al encargo. Los cuatro especialistas carecen de permiso para despachar subagentes. [Configuración compartida](../../internal/avalanche/opencode.json) · [Permisos de OpenCode](https://opencode.ai/docs/permissions/)

### OpenCode directo

El proyecto instala la definición compartida como `opencode.json` o incorpora sus cinco perfiles y `default_agent` a la configuración existente. Los agentes usan el modelo configurado en OpenCode o un `agents.<id>.model` específico. Tifa usa los checks autorizados en la configuración de OpenCode del proyecto, mediante comandos concretos permitidos o una herramienta configurada para ese fin. Si un check requerido carece de un medio de ejecución autorizado, queda pendiente en el plan. [Configuración de OpenCode](https://opencode.ai/docs/config/) · [Permisos de OpenCode](https://opencode.ai/docs/permissions/)

### OpenCode con Kizuna

El adaptador incorpora la misma definición al generar `opencode.json` y añade el proveedor del gateway. Traduce cada ID de OpenCode al rol de la tabla para asignar su modelo o alias. Con rutas registradas, por ejemplo, Barret llama a `red-xiii`, OpenCode envía la inferencia a `kizuna/role-architect` y el gateway selecciona el modelo concreto. Con perfiles fijos, el adaptador asigna el modelo configurado para ese rol. El lanzador temporal incluye la definición en su configuración generada porque deshabilita la carga de configuración del proyecto. La instalación persistente usa la misma definición y conserva los modos de configuración que admite el instalador. [Lanzador y adaptador](../../internal/kizuna/clients.go) · [Enrutamiento del gateway](../../internal/kizuna/gateway.go)

Cuando el puente autorizado de QA esté habilitado, el adaptador asigna su herramienta al ID `tifa`. Quien ejecuta OpenCode directamente puede configurar su propio mecanismo de QA. Aerith usa los permisos de edición de OpenCode en ambos modos para actualizar los documentos y el plan. [Puente del adaptador](../OPENCODE_ADAPTER.md)

## Validación desde la interfaz

Las [pruebas de Avalanche](../../internal/avalanche/test/avalanche_test.go) cubren la instrucción de esperar el resultado en segundo plano y el permiso de Aerith sobre el plan. La prueba de integración opcional `TestAvalancheResume` usa dos procesos reales de OpenCode y respuestas de modelo programadas. El primer proceso guarda el plan y el cambio de código con la configuración directa. El segundo arranca con un historial vacío y la configuración generada por Kizuna, retoma desde QA, guarda la documentación y cierra la tarea. La prueba pasa un proveedor simulado a la configuración generada.

Los siguientes escenarios describen el comportamiento esperado, incluidos los casos que requieren comprobación adicional.

- Una sesión nueva abre con Barret (`barret`). Una petición de diseño produce una sesión hija de Red XIII (`red-xiii`) y un informe breve con referencias.
- La distribución registra los cinco perfiles en OpenCode. El mismo encargo delega al mismo agente en OpenCode directo y con Kizuna. Con rutas registradas, verificar que `red-xiii` usa `role-architect` y que el gateway resuelve su modelo.
- Si se pide un diseño escrito, `docs` guarda el informe como documento de proyecto con las decisiones confirmadas y los puntos abiertos. El coordinador comunica el resultado con un enlace al documento.
- Un Markdown con entregables dependientes produce paquetes con alcance y criterios. Cada paquete nuevo recibe solo el contexto necesario y arranca cuando sus dependencias están resueltas.
- Una orden explícita de implementar un Markdown con alcance claro produce una delegación sin una aprobación adicional del plan.
- En una ejecución con un paquete activo, otro paquete listo espera el informe del primero. Un fallo se refleja en el estado antes de avanzar con cualquier paquete dependiente.
- Una orden lista para implementar en el chat genera un plan Markdown antes de la primera edición de código. El plan conserva las instrucciones y agrega el detalle técnico pertinente.
- Después de implementar y verificar cada tarea, `docs` actualiza la documentación y marca su checkbox. Las tareas pendientes conservan sus checkboxes abiertos, con el motivo cuando hay un bloqueo.
- Un check requerido fallido o pendiente deja abierta la tarea y detiene sus dependientes. Un check opcional pendiente queda registrado junto con las comprobaciones ejecutadas.
- Un fallo reproducible que se pueda corregir dentro del alcance sigue la secuencia `developer`, `qa` y, si la verificación pasa, `docs`. Si vuelve a ocurrir sin evidencia nueva, el plan conserva el check fallido y registra el bloqueo.
- Al interrumpir una sesión después de que `developer` edita archivos y antes de que `qa` informe, otra sesión retoma el plan y verifica lo que ya se aplicó. Si había un subagente activo, reconcilia su estado antes de lanzar otro. La reanudación preserva los cambios ya hechos y procede con lo que falta.
- Si la sesión se interrumpe después del despacho y antes de registrar el identificador de la sesión hija, al retomar el plan Barret indica que el despacho está por confirmar. Si sigue sin poder determinar si la ejecución anterior terminó, conserva la pausa y comunica el bloqueo.
- Al relanzar `kizuna opencode` después de un cierre normal, el coordinador puede retomar el trabajo desde el plan aunque haya desaparecido el historial de OpenCode.
