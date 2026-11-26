"""
Ollama Yerel LLM İstemcisi
===========================
Harici kütüphane bağımlılığı olmaksızın (standart Python urllib ile)
yerel Ollama REST API'si ile haberleşir.

Desteklenen Özellikler:
- Sağlık kontrolü (Health check & Model listesi)
- Tekil metin/istek üretimi (/api/generate)
- JSON format zorlama (Qwen/Llama için format="json")
- Sohbet modu (/api/chat)
- Zaman aşımı ve zarif hata yönetimi (Graceful degradation)
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any, Optional, Union

from config.settings import settings

logger = logging.getLogger(__name__)


class OllamaClient:
    """Ollama REST API istemcisi."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> None:
        self.base_url = (base_url or getattr(settings, "ollama_base_url", "http://10.69.0.20:11434")).rstrip("/")
        self.model = model or getattr(settings, "ollama_model", "qwen2.5:7b-instruct")
        self.timeout = timeout or getattr(settings, "ollama_timeout", 45.0)

    def check_health(self) -> tuple[bool, str, list[str]]:
        """
        Ollama sunucusunun ayakta olup olmadığını ve yüklü modelleri kontrol eder.
        
        Returns:
            (is_online, message, model_names)
        """
        url = f"{self.base_url}/api/tags"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "SEDA-CDSS/1.0"})
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
                    msg = f"Ollama çevrimiçi ({len(models)} model yüklü)."
                    return True, msg, models
                return False, f"Ollama HTTP {resp.status} döndü.", []
        except urllib.error.URLError as e:
            return False, f"Ollama bağlantı hatası: {e.reason}", []
        except Exception as e:
            return False, f"Ollama erişilemedi: {e}", []

    def generate(
        self,
        prompt: str,
        system: Optional[str] = None,
        format: Optional[Union[str, dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        num_ctx: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> str:
        """
        /api/generate endpoint'ini çağırır.

        Args:
            prompt: Kullanıcı promptu
            system: Sistem talimatı
            format: "json", JSON Schema sözlüğü veya None
            temperature: Üretim sıcaklığı (varsayılan: 0.1)
            max_tokens: Maksimum üretilecek token sayısı
            num_ctx: Context pencere boyutu (VRAM ve dikkat kalitesi için opsiyonel)
            timeout: İstek bazlı zaman aşımı (sn); None ise self.timeout

        Returns:
            Üretilen ham metin yanıtı
        """
        url = f"{self.base_url}/api/generate"
        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
        }

        if system:
            payload["system"] = system

        if format:
            payload["format"] = format

        options: dict[str, Any] = {}
        if temperature is not None:
            options["temperature"] = temperature
        else:
            options["temperature"] = getattr(settings, "llm_temperature", 0.1)

        if max_tokens is not None:
            options["num_predict"] = max_tokens

        if num_ctx is not None:
            options["num_ctx"] = num_ctx

        if options:
            payload["options"] = options

        effective_timeout = self.timeout if timeout is None else timeout
        json_bytes = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=json_bytes,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "SEDA-CDSS/1.0",
            },
        )

        try:
            with urllib.request.urlopen(req, timeout=effective_timeout) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"Ollama HTTP {resp.status} hatası.")
                result_data = json.loads(resp.read().decode("utf-8"))
                return result_data.get("response", "").strip()
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="replace")
            logger.error("[Ollama] HTTPError %d: %s", e.code, err_body)
            raise RuntimeError(f"Ollama API hatası ({e.code}): {err_body}") from e
        except urllib.error.URLError as e:
            logger.error("[Ollama] URLError: %s", e.reason)
            raise ConnectionError(f"Ollama sunucusuna ulaşılamadı ({self.base_url}): {e.reason}") from e
        except TimeoutError as e:
            logger.error("[Ollama] Zaman aşımı (%ss)", effective_timeout)
            raise TimeoutError(f"Ollama {effective_timeout} saniye içinde yanıt vermedi.") from e

    def chat(
        self,
        messages: list[dict[str, str]],
        format: Optional[Union[str, dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        num_ctx: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> str:
        """
        /api/chat endpoint'ini çağırır.
        
        Args:
            messages: [{"role": "system"|"user"|"assistant", "content": "..."}]
        """
        url = f"{self.base_url}/api/chat"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
        }

        if format:
            payload["format"] = format

        options: dict[str, Any] = {}
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        if num_ctx is not None:
            options["num_ctx"] = num_ctx
        if options:
            payload["options"] = options

        effective_timeout = self.timeout if timeout is None else timeout
        json_bytes = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=json_bytes,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "SEDA-CDSS/1.0",
            },
        )

        try:
            with urllib.request.urlopen(req, timeout=effective_timeout) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"Ollama chat HTTP {resp.status} hatası.")
                result_data = json.loads(resp.read().decode("utf-8"))
                return result_data.get("message", {}).get("content", "").strip()
        except Exception as e:
            logger.error("[Ollama Chat] Hata: %s", e)
            raise


# Kolay erişim için singleton istemci
ollama_client = OllamaClient()
