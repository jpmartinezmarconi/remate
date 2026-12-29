# Remate Martínez Online

Entrada de despliegue para la aplicación Flask del repositorio. La fábrica, las rutas, los modelos, las plantillas y los recursos estáticos se mantienen en el directorio raíz; `main.py` carga esa aplicación para conservar la configuración actual de Render con `MiProyecto` como Root Directory.

## Requisitos

- Python 3.10 o superior
- `pip`

## Ejecutar localmente

Desde esta carpeta, crea y activa un entorno virtual, instala las dependencias y ejecuta la aplicación compartida:

```sh
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
flask --app main init-db
flask --app main run --debug
```

Abre <http://127.0.0.1:5000>. La ruta `/api/health` devuelve el estado de salud en JSON.

El archivo `.env` contiene valores de desarrollo. `DATABASE_URL` admite SQLite para local y URLs PostgreSQL para producción. En Render, configura `DATABASE_URL` con una base PostgreSQL persistente de Neon en el servicio web. La aplicación se niega a iniciar en Render si falta la variable o apunta a SQLite, cuyo almacenamiento local puede perderse al desplegar. Configura `PASSWORD_AREA_PRIVADA` localmente y como variable de entorno en Render; no guardes contraseñas en Git. No uses la clave secreta de desarrollo en un entorno publicado.

## Base de datos

El esquema de la aplicación se aplica con `flask --app main db upgrade`. La configuración de SQLite local y PostgreSQL se lee desde el directorio raíz del repositorio. En Render, `wsgi.py` aplica las migraciones pendientes al iniciar. Las fotos nuevas se guardan en Cloudinary, con un máximo de 8 MB por foto y sin límite en la cantidad. Configura `CLOUD_NAME_CLOUDINARY`, `API_KEY_CLOUDINARY` y `API_SECRET_CLOUDINARY` en el servicio.

Tras desplegar, haz una copia de seguridad de Neon y ejecuta `flask --app main migrate-photos-to-cloudinary` en la consola de Render. El comando verifica cada copia antes de quitar el binario de Neon y puede reanudarse si falla. Las fotos antiguas permanecen visibles mientras tanto. Las fotos eliminadas de la aplicación no se eliminan automáticamente de Cloudinary porque pueden compartirse con lotes republicados.

El área privada `/area-privada` permite crear grupos de ventas independientes y asignarles lotes, administrar comisión, modalidad, cantidad, fotos e inicio programado en hora de Uruguay. Las subastas online duran de 1 hora a 30 días (contados por fechas de Uruguay); al republicar varios lotes se eligen la cantidad y el plazo en días de cada uno y cierran a las 22:00 h de Uruguay. Con una venta pagada solo se republica el restante. El panel tiene un buscador por número de lote, descripción o palabras. Se pueden sacar fotos con la cámara al crear, editar o republicar un lote. Las fichas y tarjetas de subastas online muestran una cuenta regresiva que se resalta en rojo durante el último minuto. Los grupos y lotes se pueden eliminar si no tienen pujas o pagos registrados, para conservar el historial. La primera oferta puede igualar el precio base o superar ese monto libremente; desde la segunda puja se aplican incrementos de $U 50 hasta $U 500, $U 100 hasta $U 2.000, $U 500 hasta $U 10.000 y $U 1.000 por encima de ese valor, según el precio actual. Al finalizar un lote con historial, se puede relanzar desde su edición con un nuevo número, descripción y precio, eligiendo publicarlo ahora o programarlo para que aparezca como “Próximamente”; la nueva ronda tiene cuenta regresiva propia y conserva el historial anterior. La portada admite hasta cinco grupos y cinco lotes destacados por grupo; `/subastas-activas` muestra solo lotes en curso y `/proximas-subastas` los que aún no comenzaron. Los lotes cerrados que recibieron ofertas se conservan en la sección «Lotes subastados» de la página activa. Las cuentas registradas pueden suscribirse a recordatorios por correo 24 horas antes. La Neon Function `auctionreminders` llama al endpoint privado de Render cada cinco minutos para procesar recordatorios, avisos de cierre y avisos de pujas superadas.

El área privada también incluye secciones para consultar todas las pujas con los datos de contacto de cada participante y todas las cuentas de clientes registradas. El acceso a ambas requiere autenticarse en `/area-privada`.

Después de la primera oferta manual, el botón de ofertar calcula y registra automáticamente el precio actual más un incremento. Si el precio cambia antes de confirmar, el usuario debe revisar la nueva oferta.

El panel de usuario `/cuenta` permite actualizar sus datos, revisar las subastas en que participó y las ganadas, y registrar una forma de pago para los lotes adjudicados. Los usuarios pueden marcar artículos favoritos y verlos en Inicio; también se muestran los últimos ocho artículos visitados en el mismo navegador. Tras pujar correctamente se recomiendan hasta cuatro lotes del mismo grupo, completados con otros disponibles. Si otra persona supera una oferta, se intenta enviar inmediatamente un correo al participante desplazado; si falla, queda pendiente para reintento. El programador externo de Neon revisa los avisos pendientes cada cinco minutos y también sirve como reintento; el servicio web no mantiene un proceso de sondeo por minuto. Los fallos externos pueden impedir cumplir ese plazo. También avisa por correo a cada participante cuando faltan entre 25 y 30 minutos para el cierre, una sola vez por lote y usuario. El ganador puede elegir transferencia al BROU (cuenta Nº 001901236, JUAN MARTINEZ) o a la cuenta Prex Nº 1224579; el pago queda pendiente de confirmación. En los lotes por unidades se oferta el precio de cada una y el único ganador elige al cierre cuántas lleva; el total se calcula sobre esa cantidad, más comisión.

Si un cliente olvida su contraseña, puede solicitar desde Ingresar un enlace firmado de recuperación por correo; vence en una hora y es de un solo uso. Requiere la configuración SMTP del servicio.

El botón de pago registra el método y abre eBROU o el sitio oficial de Prex. El comprador debe ingresar manualmente el importe y los datos de cuenta; el pago permanece pendiente hasta que Remate Martínez confirme su recepción.

Si un cliente olvida su contraseña, puede solicitar desde Ingresar un enlace firmado de recuperación por correo; vence en una hora y es de un solo uso. Requiere la configuración SMTP del servicio.

La portada explica el funcionamiento del remate, incluyendo la comisión general del 20% (se verifica el porcentaje propio de cada lote), la modalidad por lote o por unidad, y las opciones de envío y retiro. El menú principal presenta Inicio, Ingresar/Crear cuenta (o Mi cuenta), Subastas activas, Próximas subastas, Cómo funciona, Contacto y Área privada, en ese orden. Su barra utiliza cristal translúcido con reflejos neón azules y rojos.

El bot `@rematemartinezbot` responde consultas sobre remates y lotes mediante el webhook HTTPS `/telegram/webhook`. Configura `TELEGRAM_BOT_TOKEN` (token de BotFather) y `TELEGRAM_WEBHOOK_SECRET` como secretos del servicio web de Render. Tras desplegar y configurar ambas variables, ejecuta `python set_telegram_webhook.py` desde este directorio para registrar el webhook y los comandos `/start`, `/help` y `/id`. Para recibir avisos de subastas finalizadas, iniciá un chat privado con el bot, enviá `/id` y guardá el número que responde como `TELEGRAM_NOTIFICATION_CHAT_ID` en Render. No publiques el token ni el identificador del chat.

## Desplegar en Render

1. Selecciona el repositorio `jpmartinezmarconi/remate`.
2. Configura **Root Directory** como `MiProyecto`.
3. Usa `pip install -r requirements.txt` para compilar y `gunicorn wsgi:app` para iniciar.
4. Configura `DATABASE_URL`, `REMINDER_TRIGGER_SECRET`, `PASSWORD_AREA_PRIVADA`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` y `TELEGRAM_NOTIFICATION_CHAT_ID` como variables del servicio web. Para los avisos de correo, configura `gmail_SMTP` directamente en Render con la contraseña de aplicación de `inforemateonline@gmail.com` y define `PUBLIC_BASE_URL`. Se utiliza Gmail SMTP (`smtp.gmail.com`, puerto `587` con STARTTLS); `CONTACT_EMAIL` define por separado el destinatario de los avisos de gestión. `gmail_SMTP` tiene prioridad sobre la configuración SMTP anterior. No guardes contraseñas en el repositorio. El correo y Telegram recibirán un aviso único cuando finalice cada subasta, con ganador o sin ofertas. El punto de entrada WSGI aplica las migraciones pendientes antes de aceptar solicitudes. La Neon Function y su disparador se despliegan con `deploy_neon_reminders.ps1`.

No guardes secretos ni valores reales de conexión en el repositorio.

Si un mensaje llega a Spam, comprobá la advertencia y los resultados SPF, DKIM y DMARC en «Mostrar original» de Gmail. El remitente actual usa `gmail.com`, cuya autenticación gestiona Google; no modifiques el DNS del dominio web para autenticar esa cuenta. Las mejoras de formato no garantizan la bandeja de entrada. Consultá las [directrices de Google](https://support.google.com/mail/answer/81126?hl=es).

## Estructura

- `main.py`: adapta la configuración de Root Directory de Render a la aplicación del repositorio.
- `wsgi.py`: punto de entrada WSGI para Gunicorn.
- `render.yaml`: dependencias, migraciones y comprobación de salud del servicio.
- `render.yaml`: configuración de servicio independiente.
