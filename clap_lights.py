import re
import time
import struct
import math
import threading
import subprocess
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import sounddevice as sd
from miio import Yeelight

# --- CONFIGURACION LUCES XIAOMI (RED LOCAL) ---
# Reemplaza las IPs, tokens de 32 caracteres y modelos por los de tus propios dispositivos.
# Puedes obtener estos datos ejecutando: python3 -m micloud o Xiaomi-cloud-tokens-extractor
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

POLL_INTERVAL_SECS = 2.0   # Sincroniza estado real por LAN cada 2s (mantiene Wi-Fi despierto)

# --- PARAMETROS DEL DETECTOR DE APLAUSOS ---
CHANNELS = 1
BLOCK_DURATION = 0.02        # Bloques de 20 ms
CALIBRATION_SECS = 2.0       # Calibracion inicial
HISTORY_BLOCKS = 750         # 15 segundos de historial continuo para recalibrar

MIN_CLAP_GAP = 0.12          # Minimo 120 ms entre palmadas
MAX_CLAP_DURATION = 0.16     # Permite eco de habitacion hasta 160 ms
MIN_SILENCE_BETWEEN = 0.04   # Exige al menos 40 ms bajo umbral entre 2 aplausos
MAX_WINDOW = 1.0             # Ventana maxima entre 1er y 2do aplauso
EXTRA_CLAP_WAIT = 0.28       # Espera para descartar 3er aplauso
COOLDOWN = 0.9               # Pausa tras confirmar doble aplauso

MIN_CREST_FACTOR = 2.6       # Pico / RMS sobre senal (filtra roce de sabanas y friccion)
STD_MULTIPLIER = 6.5         # Sensibilidad sobre ruido base en tiempo real
DEBUG_SOUNDS = False         # Cambiar a True para ver energia, crest y duracion en consola


class XiaomiLightsController:
    def __init__(self, luces):
        self.luces = luces
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=len(luces))
        self.alguna_prendida = False

        self._sync_state()
        threading.Thread(target=self._poll_loop, daemon=True).start()

    def _enviar_con_reintento(self, fn, reintentos=2):
        ultimo_error = None
        for _ in range(reintentos):
            try:
                return fn()
            except Exception as e:
                ultimo_error = e
                time.sleep(0.05)
        raise ultimo_error

    def _sync_state(self):
        try:
            futuros = [
                self.pool.submit(
                    self._enviar_con_reintento,
                    lambda b=bulb: b.status().is_on,
                )
                for _, bulb in self.luces
            ]
            estados = []
            for f in futuros:
                try:
                    estados.append(f.result(timeout=4.0))
                except Exception:
                    pass
            if estados:
                self.alguna_prendida = any(estados)
        except Exception:
            pass

    def _poll_loop(self):
        while True:
            time.sleep(POLL_INTERVAL_SECS)
            if not self.lock.locked():
                self._sync_state()

    def toggle_async(self):
        if self.lock.locked():
            return
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        with self.lock:
            t0 = time.monotonic()
            # Logica de toggle grupal:
            # Si alguna luz esta prendida -> apaga todas; si todas estan apagadas -> prende todas.
            apagar = self.alguna_prendida
            self.alguna_prendida = not apagar
            accion = "Apagadas" if apagar else "Prendidas"

            futuros = []
            for nombre, bulb in self.luces:
                fn = bulb.off if apagar else bulb.on
                futuros.append((nombre, self.pool.submit(self._enviar_con_reintento, fn)))

            errores = []
            for nombre, f in futuros:
                try:
                    f.result(timeout=4.0)
                except Exception as e:
                    errores.append(f"{nombre}: {type(e).__name__} {e}".strip())

            ms = (time.monotonic() - t0) * 1000
            if errores:
                print(f"[Xiaomi LAN] {accion} con avisos ({ms:.0f} ms) -> {', '.join(errores)}")
                self._sync_state()
            else:
                print(f"[Xiaomi LAN] {accion} en {ms:.0f} ms")


def get_mic_volume():
    try:
        res = subprocess.run(
            ["pactl", "get-source-volume", "@DEFAULT_SOURCE@"],
            capture_output=True,
            text=True,
            check=True,
        )
        match = re.search(r"(\d+)%", res.stdout)
        if match:
            return int(match.group(1))
    except Exception:
        pass
    return None


def analyze_block(raw_bytes):
    """Calcula energia paso-alto y crest factor (pico/RMS de amplitud real)."""
    count = len(raw_bytes) // 2
    if count < 2:
        return 0.0, 0.0
    samples = struct.unpack(f"<{count}h", raw_bytes)

    diff_sq_sum = 0
    sq_sum = 0
    max_amp = 0
    prev = samples[0]

    for s in samples:
        asamp = -s if s < 0 else s
        if asamp > max_amp:
            max_amp = asamp
        sq_sum += s * s

    for s in samples[1:]:
        d = s - prev
        diff_sq_sum += d * d
        prev = s

    rms_hf = math.sqrt(diff_sq_sum / (count - 1))
    rms_amp = math.sqrt(sq_sum / count)
    crest = (max_amp / rms_amp) if rms_amp > 0 else 0.0
    return rms_hf, crest


def compute_dynamic_thresholds(noise_deque):
    """Recalcula umbral absoluto y ratio usando el 75% mas silencioso del historial."""
    n = len(noise_deque)
    if n < 10:
        return 280.0, 3.8, 50.0, 0.0

    ordered = sorted(noise_deque)
    quiet_slice = ordered[: max(10, int(n * 0.75))]
    mean_n = sum(quiet_slice) / len(quiet_slice)
    var_n = sum((x - mean_n) ** 2 for x in quiet_slice) / len(quiet_slice)
    std_n = math.sqrt(var_n)

    baseline = max(mean_n, 40.0)
    min_abs = max(mean_n + (STD_MULTIPLIER * std_n), mean_n * 3.8, 260.0)
    ratio_th = max(3.8, (min_abs / baseline) * 0.85)
    return min_abs, ratio_th, baseline, std_n


def main():
    controller = XiaomiLightsController(LUCES)

    current_vol = get_mic_volume()
    vol_str = f"{current_vol}%" if current_vol is not None else "desconocido"

    device_info = sd.query_devices(kind="input")
    fs = int(device_info["default_samplerate"])
    blocksize = int(fs * BLOCK_DURATION)

    print(f"Microfono: '{device_info['name']}' ({fs} Hz) | Volumen: {vol_str}")
    print(f"Calibrando sonido ambiente durante {CALIBRATION_SECS}s...")

    noise_history = deque(maxlen=HISTORY_BLOCKS)
    clap_times = []
    last_clap_time = 0.0
    cooldown_until = 0.0
    ignore_sequence = False

    above_threshold = False
    loud_since = 0.0
    quiet_since = time.monotonic()
    peak_energy_in_event = 0.0
    peak_crest_in_event = 0.0
    current_clap_valid = False
    last_status_log = time.monotonic()

    with sd.RawInputStream(
        samplerate=fs,
        blocksize=blocksize,
        channels=CHANNELS,
        dtype="int16",
    ) as stream:
        cal_blocks = int(CALIBRATION_SECS / BLOCK_DURATION)
        for _ in range(cal_blocks):
            data, _ = stream.read(blocksize)
            e, _ = analyze_block(data)
            noise_history.append(e)

        min_abs_hf, ratio_threshold, baseline, std_noise = compute_dynamic_thresholds(noise_history)
        print(
            f"Calibrado inicial -> Base: {baseline:.0f} (±{std_noise:.0f}) | "
            f"Umbral: {min_abs_hf:.0f} | Ratio: {ratio_threshold:.1f}x"
        )
        print("Listo. Recalibracion continua activa en tiempo real (Ctrl+C para salir).\n")

        while True:
            data, _ = stream.read(blocksize)
            now = time.monotonic()
            hf_energy, crest_factor = analyze_block(data)

            if now < cooldown_until:
                continue

            min_abs_hf, ratio_threshold, baseline, std_noise = compute_dynamic_thresholds(noise_history)
            ratio = hf_energy / baseline

            if (now - last_status_log) >= 60.0:
                last_status_log = now
                print(
                    f"[Auto-ajuste] Base: {baseline:.0f} (±{std_noise:.0f}) | "
                    f"Umbral: {min_abs_hf:.0f} | Ratio: {ratio_threshold:.1f}x"
                )

            is_loud = (ratio > ratio_threshold) and (hf_energy > min_abs_hf)

            if is_loud:
                if not above_threshold:
                    above_threshold = True
                    loud_since = now
                    peak_energy_in_event = hf_energy
                    peak_crest_in_event = crest_factor
                    had_enough_silence = (now - quiet_since) >= MIN_SILENCE_BETWEEN
                    is_impulsive = crest_factor >= MIN_CREST_FACTOR

                    if is_impulsive and had_enough_silence and (now - last_clap_time) >= MIN_CLAP_GAP:
                        current_clap_valid = True
                        last_clap_time = now

                        if not ignore_sequence:
                            if not clap_times:
                                clap_times.append(now)
                            elif (now - clap_times[0]) <= MAX_WINDOW:
                                clap_times.append(now)
                                if len(clap_times) > 2:
                                    clap_times.clear()
                                    ignore_sequence = True
                            else:
                                clap_times = [now]
                    else:
                        current_clap_valid = False
                        if DEBUG_SOUNDS:
                            motivo = (
                                f"crest bajo ({crest_factor:.2f} < {MIN_CREST_FACTOR})"
                                if not is_impulsive
                                else "sin silencio previo"
                            )
                            print(f"  [Ignorado] E={hf_energy:.0f} | Crest={crest_factor:.2f} ({motivo})")
                else:
                    if hf_energy > peak_energy_in_event:
                        peak_energy_in_event = hf_energy
                    if crest_factor > peak_crest_in_event:
                        peak_crest_in_event = crest_factor

                    if current_clap_valid and (now - loud_since) > MAX_CLAP_DURATION:
                        current_clap_valid = False
                        if clap_times and clap_times[-1] == last_clap_time:
                            clap_times.pop()
                        if DEBUG_SOUNDS:
                            print(
                                f"  [Ignorado] E={peak_energy_in_event:.0f} | "
                                f"Duracion > {MAX_CLAP_DURATION*1000:.0f}ms (roce/voz)"
                            )
            else:
                if above_threshold:
                    dur_ms = (now - loud_since) * 1000
                    if current_clap_valid and DEBUG_SOUNDS:
                        print(
                            f"  [Aplauso #{len(clap_times)}] E={peak_energy_in_event:.0f} | "
                            f"Crest={peak_crest_in_event:.2f} | Dur={dur_ms:.0f}ms"
                        )
                    quiet_since = now
                above_threshold = False
                current_clap_valid = False
                noise_history.append(hf_energy)

            if ignore_sequence and (now - last_clap_time) > MAX_WINDOW:
                ignore_sequence = False

            if len(clap_times) == 2:
                if (now - clap_times[1]) >= EXTRA_CLAP_WAIT:
                    print(">>> DOBLE APLAUSO CONFIRMADO <<<")
                    controller.toggle_async()
                    clap_times.clear()
                    cooldown_until = now + COOLDOWN
            elif len(clap_times) == 1:
                if (now - clap_times[0]) > MAX_WINDOW:
                    clap_times.clear()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nDetector detenido.")
