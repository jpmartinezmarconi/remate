# Remate Martínez Online

Plataforma web de subastas construida con Flask, SQLAlchemy y PostgreSQL. Incluye registro e inicio de sesión, sesiones seguras, listado de lotes activos y pujas autenticadas con validación del precio actual. En local puede usarse SQLite; en producción se configura PostgreSQL por variables de entorno.

## Requisitos

- Python 3.10 o posterior
- PostgreSQL para producción (opcional en local)

## Desarrollo local

1. Crea y activa un entorno virtual:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

   En Windows PowerShell, activa con `.venv\\Scripts\\Activate.ps1`.

2. Instala dependencias:

   ```bash
   pip install -r requirements.txt
   ```

3. Revisa `.env` y sustituye los valores locales si lo necesitas. No guardes secretos reales en Git.

4. Inicia el servidor de desarrollo:

   ```bash
   python main.py
   ```

   Abre `http://127.0.0.1:5000`. El endpoint de comprobación está en `/api/health`.

## Base de datos y migraciones

La conexión a la base de datos se configura mediante `DATABASE_URL` en `.env`. También puedes usar `sqlite:///app.db` para desarrollo local con SQLite. En Render configura `DATABASE_URL` con la URL PostgreSQL persistente de Neon en el servicio web. La aplicación se niega a iniciar en Render si falta esta variable o apunta a SQLite: el disco local de Render es efímero y puede perder los lotes al desplegar.

El esquema de la aplicación está versionado en `MiProyecto/migrations/`. En local, aplica las migraciones:

```bash
flask --app main db upgrade --directory MiProyecto/migrations
```

Para cambios posteriores, genera una migración con `flask --app main db migrate --directory MiProyecto/migrations -m "Descripción del cambio"` y luego aplica `flask --app main db upgrade --directory MiProyecto/migrations`. El punto de entrada WSGI de Render aplica las migraciones pendientes al iniciar.

### Fotos en Cloudinary

Configura `CLOUD_NAME_CLOUDINARY`, `API_KEY_CLOUDINARY` y `API_SECRET_CLOUDINARY` en el servicio de Render y también en el entorno local si vas a subir fotos desde él. El nombre descriptivo de la clave (`KEY_NAME_CLOUDINARY`) no reemplaza el nombre de la nube ni se usa para la conexión. Las nuevas fotos se guardan en Cloudinary y Neon conserva sus referencias; las páginas enlazan las fotos directamente desde Cloudinary. Las fotos antiguas que todavía se sirven desde Neon se cachean en el navegador por un año. Si la carga falla, el lote no se guarda.

Después de desplegar y aplicar la migración del esquema, haz una copia de seguridad de Neon y ejecuta una sola vez en la consola de Render:

```bash
flask --app main migrate-photos-to-cloudinary
```

El comando sube cada foto antigua, descarga y verifica su contenido antes de quitar el binario de Neon, y confirma cada foto por separado. Si se interrumpe, las fotos pendientes permanecen en Neon y puedes ejecutar el comando nuevamente. Durante la transición se siguen mostrando las fotos antiguas. El espacio en Neon puede no disminuir inmediatamente tras quitar los binarios. Al eliminar fotos o lotes de la aplicación, los archivos de Cloudinary se conservan: pueden estar compartidos por lotes republicados y deben revisarse antes de eliminarlos allí. Una interrupción durante el guardado también puede dejar archivos sin referencia en Cloudinary.

Los modelos están en `models/`. La comisión general es del 20% y se propone como valor inicial para cada nuevo lote; el porcentaje se puede revisar para cada artículo y el valor publicado en su ficha es el aplicable. En el área privada se crean grupos de venta independientes y luego se asignan lotes a cada grupo; los grupos y lotes se pueden eliminar individualmente o en conjunto, incluso si tienen pujas o pagos. La portada muestra un máximo de cinco grupos y cinco lotes destacados por grupo; `/subastas-activas` muestra las pujas en curso y `/proximas-subastas` lista los lotes que aún no comenzaron. Los lotes finalizados con ofertas no se listan públicamente: solo se consultan en el área privada, y quien pujó los ve en su cuenta durante 24 horas tras el cierre (los ganados siguen en «Subastas que gané»). Los finalizados sin ofertas no se muestran públicamente ni se puede acceder a su ficha; permanecen en el área privada para volver a publicarlos.

En el área privada se elige la fecha de cierre de cada subasta y el cierre queda fijado a las 22:00, hora de Uruguay; la duración resultante debe ser de 1 hora a 30 días. Las fichas y tarjetas de subastas activas muestran una cuenta regresiva que se resalta en rojo durante el último minuto. En lotes en dólares, la primera puja acepta el precio base exacto y cada puja posterior aumenta US$ 50, cualquiera que sea el precio. En lotes en pesos uruguayos, la primera oferta puede igualar el precio base o ser cualquier importe superior y, desde la segunda puja, se aplican incrementos según el precio actual: $U 50 hasta $U 500, $U 100 por encima de $U 500 y hasta $U 2.000, $U 500 por encima de $U 2.000 y hasta $U 10.000, y $U 1.000 por encima de $U 10.000. En ventas por unidades, el incremento se aplica por unidad. Quien tenga la oferta más alta no puede volver a ofertar hasta que otro participante la supere.

Al crear un lote se puede seleccionar «Subasta en local de Remate» e indicar la fecha y hora de inicio y finalización en Uruguay. No se publica precio ni se admiten pujas online. El lote aparece entre los próximos o activos hasta la finalización indicada; después deja de aparecer en los listados públicos. Sus datos y horarios se pueden editar en el área privada. El aviso automático de cierre sin ofertas no se envía para estos lotes; los usuarios pueden suscribirse al recordatorio de inicio. La opción de volver a publicar desde la edición crea una nueva subasta online.

Desde la segunda oferta, el botón muestra y registra automáticamente el precio actual más un incremento, sin escribir ningún monto. Si otra persona oferta antes de confirmar, la página solicita revisar el nuevo importe. En lotes en pesos uruguayos, la primera oferta se ingresa manualmente; en dólares se acepta el precio base exacto con el botón correspondiente.

## Estadísticas

La web carga el contenedor de Google Tag Manager `GTM-5MZNPK2F`, excepto en el área privada, el panel de cuenta y las páginas de enlaces personales de recuperación y confirmación de correo. Para obtener estadísticas en Google Analytics, configura y publica dentro del contenedor una etiqueta de Google para tu propiedad GA4 con un activador de todas las páginas. No configures etiquetas que envíen datos personales; revisa también los requisitos de privacidad y consentimiento aplicables antes de activar la medición.

En «Avisos y novedades» de la página principal se puede abrir el contacto de WhatsApp o escanear su código QR, además de acceder al bot de Telegram.

## Mi cuenta y pagos

Si un cliente olvida su contraseña, puede solicitar un enlace de recuperación por correo desde la página de ingreso. El enlace firmado vence en una hora y solo puede usarse una vez; el envío requiere la configuración SMTP existente.

Al registrarse, el cliente debe confirmar su correo mediante un enlace que vence en 24 horas. Si el correo no llega o vence, puede ingresar con su usuario y contraseña para solicitar otro (máximo uno por minuto). El envío requiere SMTP y `PUBLIC_BASE_URL` configurados. Al confirmar, aparece un enlace a WhatsApp con nombre, usuario, teléfono y correo; el cliente debe adjuntar y enviar la foto de su documento manualmente. WhatsApp no informa a la web si el mensaje o la foto se enviaron. En el área privada, el enlace «Verificaciones pendientes» muestra los correos sin confirmar y los documentos que esperan revisión. El administrador debe comprobar el documento recibido y aprobar la identidad antes de que el cliente pueda ofertar o registrar compras. El enlace a WhatsApp también está disponible en «Mi cuenta» mientras la aprobación esté pendiente. Las cuentas anteriores a la migración conservan su acceso. Al cambiar el correo desde el perfil, se debe confirmar la nueva dirección antes de volver a ingresar.

El administrador también puede denegar una verificación de identidad pendiente. En «Mi cuenta» el cliente verá la denegación y podrá volver a enviar la foto por WhatsApp y solicitar una nueva revisión. Solo entonces vuelve a aparecer en las verificaciones pendientes; no puede ofertar ni comprar hasta ser aprobado. La web no comprueba el reenvío del documento ni envía un aviso por correo de la denegación.

En «Clientes registrados», el administrador puede bloquear las ofertas y compras de un cliente con identidad aprobada, indicando un motivo obligatorio visible para el cliente al ingresar a su cuenta. El cliente conserva el acceso a su cuenta, pero no puede ofertar ni registrar pagos mientras dure el bloqueo. El administrador puede editar el motivo o quitar el bloqueo; quitarlo no modifica la verificación de identidad ni otros requisitos. Las ofertas y los pagos anteriores se conservan.

Las cuentas nuevas registran nombre completo, teléfono, dirección de envío, ciudad y código postal; los usuarios existentes pueden completar sus datos en `/cuenta`. El perfil completo es necesario para ofertar. El panel incluye el historial de participación y las subastas ganadas. Los usuarios pueden guardar artículos favoritos; la página principal presenta sus favoritos y los últimos ocho artículos vistos en ese navegador. Tras una puja exitosa se sugieren hasta cuatro lotes activos o próximos del mismo grupo y, si faltan, de otros grupos. Si otro participante supera una oferta, se intenta enviar el correo inmediatamente al usuario desplazado. Si el envío falla, la puja se conserva y el aviso queda pendiente para reintento. En Render, el disparador externo de Neon revisa los avisos pendientes cada cinco minutos y también sirve como reintento; el servicio web no mantiene un proceso de sondeo por minuto. Los fallos de Gmail, Neon o Render pueden impedir cumplir el plazo de cinco minutos. El envío inmediato y el reintento se coordinan en PostgreSQL; un fallo entre la aceptación de Gmail y el registro en la base puede causar un duplicado. Quienes pujen reciben además un único correo cuando el cierre esté a entre 25 y 30 minutos, además del aviso de inicio de subasta al que se suscriban. Cada puja aceptada y cada compra registrada también generan un aviso inmediato a `CONTACT_EMAIL` (en Render, `inforemateonline@gmail.com`). Al finalizar cada subasta se envía un único correo a ese mismo destino, haya tenido ofertas o no. Si hubo ganador, el aviso incluye sus datos de contacto, la oferta y el estado del pago para coordinar la entrega; si no hubo ofertas, indica que se puede evaluar republicar el lote. Los cierres se procesan junto con los demás avisos programados cada cinco minutos. Tras el cierre, el ganador registra una transferencia al BROU (cuenta Nº 001901236, JUAN MARTINEZ) o a la cuenta Prex Nº 1224579. El pago queda pendiente hasta su confirmación. El total suma al precio final la comisión publicada para el lote (20% por defecto). En los lotes por unidades se oferta el precio de cada unidad y hay un solo ganador, que al cierre elige cuántas lleva (de 1 al total publicado) en la página de pago; el total es precio por unidad × unidades elegidas, más comisión. Hasta que elija, no se calcula ningún total.

Al elegir BROU o Prex, se registra el método y se abre el portal oficial correspondiente. El comprador debe ingresar el importe y los datos de cuenta manualmente; la redirección no inicia ni verifica la transferencia y el pago queda pendiente hasta su confirmación.

## Entrega de correo y spam

Los mensajes se envían desde `inforemateonline@gmail.com` mediante Gmail; la autenticación SPF, DKIM y DMARC de ese dominio depende de Google, no de los registros DNS del dominio web. Para diagnosticar un mensaje que llegó a Spam, abrilo en Gmail y revisá la advertencia y «Más» → «Mostrar original»: comprobá los resultados SPF, DKIM y DMARC sin compartir el mensaje completo ni datos personales. Si es legítimo, elegí «No es spam» y agregá el remitente a contactos. Los encabezados estándares y la identificación clara ayudan, pero no garantizan la bandeja de entrada.

Si en el futuro se cambia el remitente a una dirección del dominio propio, el proveedor elegido debe configurar SPF, DKIM y DMARC para ese dominio y autorizar la dirección; no basta con cambiar el campo From. Consultá las [directrices de Google para remitentes](https://support.google.com/mail/answer/81126?hl=es).

## Área privada

Las subastas en el local también tienen una duración máxima de 30 días.

El área privada incluye las secciones «Historial de pujas», con ofertas y datos de contacto de cada participante; «Ventas», con lotes cerrados que tuvieron pujas y sus ofertas ganadoras; y «Clientes registrados», con los datos de las cuentas. Todas requieren iniciar sesión en el área privada. En «Ventas» se puede marcar manualmente cada lote como pagado o pendiente; esto no verifica ninguna transferencia bancaria. Si el ganador de un lote por unidades todavía no eligió la cantidad, hay que indicarla para marcarlo como pagado. También se puede imprimir o descargar una venta individual o seleccionar varias: la descarga es un CSV para hojas de cálculo y la vista de impresión permite guardar como PDF desde el navegador. Ambos documentos incluyen datos de contacto del comprador y deben manejarse con cuidado. Desde «Ventas» también se puede eliminar un lote tras confirmar la operación; se avisa si está pendiente de pago y se borran definitivamente sus registros asociados. Los avisos automáticos de pujas y adjudicaciones siguen funcionando independientemente de esa página.

`/area-privada` permite crear grupos de ventas independientes y asignarles lotes con número, precio base, moneda (pesos uruguayos o dólares), comisión porcentual, modalidad de venta, cantidad, duración máxima de 30 días, fotos y fecha de inicio. Los precios, pujas, pagos y avisos muestran la moneda que se eligió para el lote; los lotes existentes conservan pesos uruguayos. Desde la lista de lotes se puede abrir cada uno para editar sus datos, sustituir o agregar fotos y guardar los cambios. Si un lote ya tiene pujas o pagos, se pueden corregir su título, descripción y fotos, pero se protegen los datos de la ronda anterior para conservar el historial. Una vez finalizado, haya tenido ofertas o no, también se puede republicar individualmente o seleccionar varios lotes dentro de un mismo grupo para republicarlos juntos. Una republicación conserva el grupo, el precio base original y la moneda; mantiene intacto el historial anterior y permite ajustar la cantidad, la modalidad, las fechas y las fotos en el caso individual. Cada republicación crea una ronda independiente con su propia cuenta regresiva. Los lotes solo pueden republicarse en su grupo original y no se puede convertir en activa una ronda mientras ya exista otra publicación activa o próxima del mismo número dentro de ese grupo. Al eliminar grupos o lotes con historial se solicita confirmación y se advierte si hay ventas pendientes de pago. La eliminación es definitiva y también borra pujas, pagos y demás registros asociados. Las fechas se ingresan en hora de Uruguay. Las cuentas registradas pueden pedir un recordatorio por email 24 horas antes; si se suscriben dentro de las últimas 24 horas, el aviso se envía en el siguiente ciclo programado. Desde el panel se eligen los lotes destacados de cada grupo. Configura `PASSWORD_AREA_PRIVADA` como variable de entorno local o de Render; no guardes contraseñas en Git. Las fotos nuevas se almacenan en Cloudinary, sin límite de cantidad y con un máximo de 8 MB por archivo. Solo se aceptan JPG, PNG, GIF y WebP.

En «Carrusel de fotos» se eligen hasta 8 fotos de los lotes activos y próximos (pueden ser varias del mismo lote): el orden de los clics define el orden en la portada y se puede ajustar con las flechas antes de guardar. Al finalizar un lote sus fotos se ocultan solas; al republicarlo hay que volver a elegirlas. Si no queda ninguna foto elegida visible, el carrusel se arma automáticamente como antes. Requiere aplicar la migración del esquema.

En el panel privado cada lote ocupa una sola fila, con la ronda más reciente y un desplegable para consultar o eliminar rondas anteriores. Al republicar varios lotes seleccionados se abre una pantalla para elegir, lote por lote, la cantidad y un plazo de 1 a 30 días; se publican de inmediato y cierran a las 22:00 h de Uruguay del día elegido. Si la venta está pagada solo se puede republicar el restante (un lote vendido completo queda afuera); si el pago está pendiente o el ganador no eligió, la cantidad la decide el administrador. Al crear, editar o republicar un lote se pueden sacar fotos con la cámara del celular (en computadora se abre el selector de archivos); en la republicación las fotos nuevas se agregan a las que se copian de la ronda anterior. Arriba del panel hay un buscador por número de lote, descripción o palabras del título, sin distinguir mayúsculas ni acentos. El máximo de 30 días de las subastas online se cuenta por fechas de Uruguay. La selección y eliminación por lotes afectan solo a las rondas visibles; eliminar un grupo completo elimina todas sus rondas. La migración agrupa rondas existentes con el mismo número dentro del mismo grupo; no puede identificar automáticamente republicaciones anteriores que hayan cambiado de número. Las nuevas republicaciones quedan vinculadas aunque cambie el número.

## Bot de Telegram

El bot `@rematemartinezbot` usa un webhook HTTPS (`/telegram/webhook`) para responder consultas sobre remates y lotes. En Render, configura `TELEGRAM_BOT_TOKEN` con el token de BotFather y `TELEGRAM_WEBHOOK_SECRET` con un valor aleatorio de 1 a 256 letras, números, guiones o guiones bajos. Desde «Mi cuenta», cada participante puede vincular su chat con el botón «Vincular con Telegram»; la autorización vence a los 10 minutos. Si superan una de sus pujas recibirá un mensaje privado con un enlace directo al lote. Para recibir avisos generales al finalizar subastas, iniciá un chat privado con el bot, enviá `/id` y guardá el número que responde como `TELEGRAM_NOTIFICATION_CHAT_ID` en Render. No compartas ni guardes el token o los identificadores de chat en Git. `PUBLIC_BASE_URL` debe apuntar a la URL HTTPS del servicio (Render la expone como `RENDER_EXTERNAL_URL` si no se define).

Después de desplegar y cargar esas variables, ejecuta desde el directorio `MiProyecto` en la consola de Render:

```bash
python set_telegram_webhook.py
```

El script registra la URL segura del webhook y los comandos `/start`, `/help` y `/id`. Para volver a registrar el webhook tras cambiar el dominio o el secreto, ejecuta el comando nuevamente.

## Despliegue en Render

Render sirve la aplicación web y Neon almacena la base de datos PostgreSQL. Configura `DATABASE_URL` y `REMINDER_TRIGGER_SECRET` en el servicio web de Render; no uses SQLite en producción. Para los avisos por email, una Neon Function llama al endpoint privado `/api/internal/process-reminders` cada cinco minutos. Configura `gmail_SMTP` en Render con la contraseña de aplicación de `inforemateonline@gmail.com`; se utiliza SMTP de Gmail en el puerto `587` con STARTTLS. Esta variable tiene prioridad sobre la configuración SMTP anterior. El destino de los avisos de gestión se configura por separado en `CONTACT_EMAIL`. `PUBLIC_BASE_URL` se usa para los enlaces de recordatorios. No guardes contraseñas en el repositorio. Render genera `SECRET_KEY` automáticamente. No uses el servidor de desarrollo en producción.

### Programar avisos por email con Neon

Desde `MiProyecto`, instala la CLI de Neon (`npm install -g neon@latest`), inicia sesión con `neon login` y enlaza el proyecto con `neon link`. Crea un secreto aleatorio con `python -c "import secrets; print(secrets.token_urlsafe(32))"` y configura el mismo valor, sin publicarlo, como `REMINDER_TRIGGER_SECRET` en el servicio web de Render. En Render, configura `gmail_SMTP` con la contraseña de aplicación de Gmail y revisa `CONTACT_EMAIL`, `PUBLIC_BASE_URL` y `TELEGRAM_NOTIFICATION_CHAT_ID`.

Con el repositorio actualizado, ejecuta el script una vez desde PowerShell para desplegar la función y registrar el disparador cada cinco minutos (UTC). El script solicita el secreto de forma oculta:

```powershell
.\deploy_neon_reminders.ps1
```

No guardes la clave en Git ni la compartas por chat. La ruta rechaza solicitudes sin la clave válida y la función solo acepta invocaciones con el encabezado de Neon.

## Estructura

- `app/`: fábrica Flask, rutas, modelos y extensión de base de datos.
- `templates/` y `static/`: interfaz web adaptable a móviles y recursos gráficos, incluido el logo de Remate Martínez y el acceso al bot de Telegram.
- `config.py`: configuración desde variables de entorno.
- `main.py`: punto de entrada local y WSGI.
