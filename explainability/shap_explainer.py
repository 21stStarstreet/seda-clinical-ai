"""
SHAP Explainability
===================
Her label için TreeExplainer kullanarak SHAP değerleri hesaplar.
Doktora gösterilecek açıklama çıktısını üretir.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import numpy as np
import shap

from config.settings import LABEL_NAMES, LABEL_DISPLAY_NAMES
from explainability.feature_labels import (
    FEATURE_DISPLAY_MAP as _FEATURE_DISPLAY_MAP,
    get_feature_display_name as _feature_display_name,
)

# Matplotlib backend ayarı (headless sunucu için)
os.environ.setdefault("MPLBACKEND", "Agg")
import matplotlib.pyplot as plt


class SHAPExplainer:
    """
    Binary Relevance modellerini SHAP ile açıklayan servis.
    Her label için ayrı TreeExplainer bulundurur.
    """

    def __init__(
        self,
        models: dict,               # {label: XGBClassifier}
        feature_names: list[str],
    ):
        self.feature_names = feature_names
        self.explainers = {}

        for label, model in models.items():
            self.explainers[label] = shap.TreeExplainer(model)

        print(f"[SHAP] {len(self.explainers)} explainer hazırlandı.")

    def explain_single(
        self,
        X: np.ndarray,
        top_n: int = 5,
    ) -> dict:
        """
        Tek bir örnek için SHAP açıklaması üret.

        Args:
            X: [1, n_features] şeklinde özellik matrisi (pipeline çıktısı).
            top_n: Gösterilecek en etkili özellik sayısı.

        Returns:
            Her label için SHAP analiz sözlüğü.
        """
        explanations = {}

        for label, explainer in self.explainers.items():
            shap_values = explainer.shap_values(X)

            # shap_values: [1, n_features] → [n_features]
            if isinstance(shap_values, list):
                # Binary classification: indeks 1 = pozitif sınıf
                sv = shap_values[1][0] if len(shap_values) > 1 else shap_values[0][0]
            else:
                sv = shap_values[0]

            # Özellik → SHAP değeri eşleştir (rule_* sentetik değişkenleri hariç tut)
            feature_shap = {k: v for k, v in zip(self.feature_names, sv.tolist()) if not k.startswith("rule_")}

            # Tüm özellikleri mutlak etkiye göre sırala (en etkili önce)
            all_sorted_factors = sorted(
                feature_shap.items(),
                key=lambda x: abs(x[1]),
                reverse=True,
            )

            def _format_factor_list(pairs: list[tuple[str, float]]) -> list[dict]:
                items = []
                for feat_name, shap_val in pairs:
                    if shap_val > 0:
                        direction = "karar yönünde"
                        sign_prefix = "+"
                    elif shap_val < 0:
                        direction = "karar aleyhine"
                        sign_prefix = ""
                    else:
                        direction = "etkisiz"
                        sign_prefix = ""
                    items.append({
                        "ozellik": _feature_display_name(feat_name),
                        "ozellik_kodu": feat_name,
                        "shap_degeri": round(float(shap_val), 4),
                        "etki": f"{sign_prefix}{shap_val:.3f} ({direction})",
                    })
                return items

            all_formatted_factors = _format_factor_list(all_sorted_factors)
            formatted_factors = all_formatted_factors[:top_n]

            explanations[label] = {
                "label_adi": LABEL_DISPLAY_NAMES[label],
                "base_value": round(float(np.squeeze(explainer.expected_value)), 4),
                "top_faktorler": formatted_factors,
                "tum_faktorler": all_formatted_factors,
                "tum_shap": {k: round(v, 4) for k, v in feature_shap.items()},
            }

        return explanations

    def plot_waterfall(
        self,
        X: np.ndarray,
        label: str,
        save_path: Optional[str] = None,
        show: bool = False,
    ) -> None:
        """Waterfall plot — tek tahmin açıklaması."""
        explainer = self.explainers[label]
        shap_values = explainer(X)

        plt.figure(figsize=(10, 6))
        shap.plots.waterfall(shap_values[0], show=False)
        plt.title(f"SHAP Waterfall — {LABEL_DISPLAY_NAMES[label]}", fontsize=13)
        plt.tight_layout()

        if save_path:
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            plt.savefig(save_path, dpi=150, bbox_inches="tight")
            print(f"[SHAP] Waterfall plot kaydedildi: {save_path}")

        if show:
            plt.show()
        plt.close()

    def plot_summary(
        self,
        X_test: np.ndarray,
        label: str,
        save_path: Optional[str] = None,
        show: bool = False,
    ) -> None:
        """Summary plot — tüm test seti için global özellik önemi."""
        explainer = self.explainers[label]
        shap_values = explainer.shap_values(X_test)

        if isinstance(shap_values, list):
            sv = shap_values[1] if len(shap_values) > 1 else shap_values[0]
        else:
            sv = shap_values

        plt.figure(figsize=(10, 8))
        shap.summary_plot(
            sv, X_test,
            feature_names=self.feature_names,
            show=False,
        )
        plt.title(f"SHAP Global Önemi — {LABEL_DISPLAY_NAMES[label]}", fontsize=13)
        plt.tight_layout()

        if save_path:
            Path(save_path).parent.mkdir(parents=True, exist_ok=True)
            plt.savefig(save_path, dpi=150, bbox_inches="tight")
            print(f"[SHAP] Summary plot kaydedildi: {save_path}")

        if show:
            plt.show()
        plt.close()


# Görüntüleme eşlemeleri `explainability/feature_labels.py` modülünden gelir.
