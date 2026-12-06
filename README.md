# Xiaomi Clap Lights Controller

Proyecto personal diseñado para aprovechar una computadora o servidor local en Linux con micrófono conectado para encender y apagar luces inteligentes de Xiaomi mediante un doble aplauso, logrando una respuesta instantánea por red local (menos de 300 ms) sin depender de la nube ni de las demoras habituales de Google Home o asistentes de voz. El script captura el audio en tiempo real con calibración dinámica del ruido ambiente, filtra falsos positivos (como voces o movimientos mediante factor de cresta y duración del impulso) y envía comandos UDP paralelos directamente a cada foco.

## Comportamiento de las luces (personalizable)

Por defecto, el script consulta en segundo plano el estado real de los dispositivos y aplica una pequeña lógica de estado: **si alguna de las luces está encendida, apaga todas; si todas están apagadas, enciende todas**. Si prefieres controlar solo una luz, alternar escenas o modificar la acción al detectar el doble aplauso, puedes adaptar fácilmente el bloque `_worker` y la lista `LUCES` dentro de `clap_lights.py` a tu gusto.

## Requisitos e instalación

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

*(En sistemas Debian/Ubuntu puede ser necesario instalar `libportaudio2` mediante `sudo apt install libportaudio2` para `sounddevice`).*

## Cómo obtener la IP, Token y Modelo de tus luces Xiaomi

Para comunicarte por red local con tus focos necesitas su **IP local**, su **token de 32 caracteres** y su **identificador de modelo**. Puedes extraerlos de tu cuenta de Xiaomi Cloud ejecutando:

```bash
curl -L https://raw.githubusercontent.com/PiotrMachowski/Xiaomi-cloud-tokens-extractor/master/token_extractor.py -o token_extractor.py
python3 token_extractor.py
```

*(Si te pide dependencias adicionales para el extractor, instala `pip install requests colorama pycryptodome pillow`).*

## Dónde configurar tus dispositivos en `clap_lights.py`

Abre `clap_lights.py` y completa la lista `LUCES` en las primeras líneas del archivo (líneas 16 a 33) reemplazando las IPs, tokens y modelos con los valores obtenidos en el paso anterior:

```python
LUCES = [
    (
        "Luz Principal",
        Yeelight(
            ip="192.168.1.XX",
            token="TU_TOKEN_DE_32_CARACTERES_AQUI_1",
            model="yeelink.light.color5",
        ),
    ),
    (
        "Lampara Secundaria",
        Yeelight(
            ip="192.168.1.YY",
            token="TU_TOKEN_DE_32_CARACTERES_AQUI_2",
            model="yeelink.light.mono6",
        ),
    ),
]
```

## Ejecución

```bash
python3 clap_lights.py
```
