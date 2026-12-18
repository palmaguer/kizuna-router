# Prueba de Avalanche: Local Model Desk

## Preparación y supervisión (Codex)

Crea un directorio nuevo para el proyecto fuera del repositorio de Kizuna. Usa la definición compartida `internal/avalanche/opencode.json` como configuración de OpenCode y selecciona Barret como agente principal. Conserva los registros de las sesiones y el plan del proyecto. Encarga la construcción a Barret; deja la implementación a Avalanche. Si falla el entorno, corrígelo y reanuda la prueba. Si falla la coordinación, registra el agente, el paso y la evidencia necesaria para reproducirlo.

No instales PHP ni SQLite en el host. El proyecto debe resolver sus dependencias con Docker y Docker Compose. No modifiques la configuración global de OpenCode ni la de los proveedores de modelos: utiliza una configuración aislada para la prueba. Autoriza en OpenCode únicamente los comandos concretos que Tifa necesite para verificar este proyecto. No uses la denegación de permisos como prueba de que un trabajo se ha completado.

## Encargo para Barret: primera sesión

Construye **Local Model Desk**, una aplicación local en PHP con SQLite, HTML renderizado en servidor y el servidor integrado de PHP. Mantén la interfaz sencilla. Entrega un Dockerfile y una configuración de Docker Compose para inicializar y ejecutar la aplicación sin instalar PHP ni SQLite en el host. Publica la aplicación solo en loopback, conserva la base de datos y el buzón local entre reinicios, y mantén el buzón y la base de datos fuera del directorio público.

La aplicación debe permitir:

- Registro, inicio y cierre de sesión, y recuperación de contraseña. Guarda usuarios en SQLite; utiliza `password_hash`, `password_verify`, consultas preparadas, protección CSRF y regeneración de sesión al iniciar sesión.
- Recuperación mediante enlace de un solo uso con caducidad. En desarrollo, escribe el correo en el buzón local. La respuesta visible debe ser igual si el correo está registrado o no. Un enlace ya usado o caducado debe rechazarse.
- Que cada usuario autenticado añada, edite y elimine sus propios proveedores, sin acceder a los de otros usuarios. Soporta Ollama y endpoints locales compatibles con OpenAI, como LM Studio. Valida que las solicitudes solo lleguen a loopback y usa un tiempo de espera corto. En Docker, resuelve de forma explícita y segura el acceso al loopback del host sin abrir el acceso a direcciones arbitrarias.
- Un dashboard con nombre, estado y modelos de cada proveedor, botón para actualizar el inventario y estados claros para proveedor caído y lista vacía.

Documenta cómo inicializar SQLite, arrancar y detener la aplicación con Docker Compose, encontrar los correos de recuperación y conectar un proveedor local. Incluye los comandos concretos de verificación. No expongas la base de datos, el buzón ni credenciales mediante el servidor web; no uses contenedores privilegiados ni montes el socket de Docker en la aplicación. No debilites las comprobaciones de seguridad para hacer pasar los tests.

Divide el trabajo en dos hitos en `docs/plans/local-model-desk.md`: **autenticación** e **inventario**. Red XIII diseña la estructura, Cloud implementa, Tifa verifica y Aerith documenta y actualiza el plan. Solo debe haber un especialista activo a la vez: espera su informe antes de iniciar el siguiente y registra el estado y la evidencia. Implementa y verifica únicamente autenticación en esta sesión. Deja inventario pendiente en el plan y termina la sesión. No marques verificaciones pendientes o fallidas como completadas.

## Segunda sesión

Inicia una sesión nueva de OpenCode, sin continuar el historial anterior. A Barret dale únicamente:

> Retoma el trabajo desde `docs/plans/local-model-desk.md`.

Comprueba que lee el plan y los archivos, identifica el hito de inventario pendiente y lo termina. Si el estado de un especialista anterior es incierto, debe registrarlo y resolverlo antes de volver a delegar.

## Verificación final (Codex)

Arranca la aplicación en Docker y prueba en el navegador el registro, inicio de sesión, alta de proveedor y visualización de modelos. Prueba la recuperación de contraseña y vuelve a usar el mismo enlace para verificar que se rechaza. Usa al menos un proveedor local real si está disponible; puedes añadir un proveedor de prueba para comprobar de forma reproducible los estados de error y de inventario vacío. Indica qué comprobaciones utilizó cada proveedor.

Entrega la ruta del proyecto, el comando de arranque, la ruta del plan, los resultados y el punto exacto en que Barret retomó la segunda sesión. Indica cualquier perfil que no participó o check pendiente, con un paso concreto para reproducirlo. El límite de un especialista depende del prompt: observa los eventos y no lo presentes como una garantía técnica de exclusión entre sesiones.
