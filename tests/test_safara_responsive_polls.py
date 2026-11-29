from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
APP_SOURCE = (ROOT / "app_safara_test.py").read_text(encoding="utf-8")
STORAGE_SOURCE = (ROOT / "safara_supabase_storage.py").read_text(encoding="utf-8")


class ResponsivePollsTests(unittest.TestCase):
    def test_poll_results_use_a_short_shared_cache(self):
        self.assertIn('@st.cache_data(ttl=15, show_spinner=False, max_entries=1)', APP_SOURCE)
        self.assertIn('def cargar_votos_remotos', APP_SOURCE)
        self.assertIn('def invalidar_votos_compartidos', APP_SOURCE)

    def test_poll_control_refreshes_independently(self):
        self.assertIn('@st.fragment(run_every="15s")', APP_SOURCE)
        control = APP_SOURCE.split('def render_control_encuesta_en_vivo', 1)[1].split(
            'def sincronizar_historial_ensayos', 1
        )[0]
        self.assertIn('recargar_votos_sin_bloquear()', control)
        self.assertIn('key=f"vote_positive_{clave}"', control)
        self.assertIn('key=f"vote_negative_{clave}"', control)
        self.assertEqual(control.count('on_click=procesar_voto_encuesta'), 2)
        self.assertNotIn('st.rerun(', control)
        self.assertNotIn('_selected_', control)

    def test_balance_adjustment_does_not_reload_administration(self):
        self.assertIn('@st.fragment\ndef render_ajuste_saldo_rapido', APP_SOURCE)
        self.assertIn('render_ajuste_saldo_rapido(usuario_actual)', APP_SOURCE)
        self.assertIn('st.session_state["_saldo_guardado"]', APP_SOURCE)

    def test_event_votes_share_the_lightweight_poll_control(self):
        self.assertIn('f"encuesta_bolo_{bolo_id}"', APP_SOURCE)
        self.assertIn('st-key-vote_positive_', APP_SOURCE)
        self.assertIn('st-key-vote_negative_', APP_SOURCE)
        self.assertIn('"A tope, se le da"', APP_SOURCE)
        self.assertIn('"No puedo, tengo lío"', APP_SOURCE)
        self.assertNotIn('"CONFIRMAR"', APP_SOURCE)

    def test_administration_prioritizes_event_launch_and_clean_download(self):
        self.assertIn('def render_lanzador_bolo_prioritario', APP_SOURCE)
        self.assertIn('render_lanzador_bolo_prioritario(usuario_actual)', APP_SOURCE)
        self.assertIn('key="financial-download"', APP_SOURCE)

    def test_dinner_poll_has_own_controls_and_uses_the_rehearsal_window(self):
        self.assertIn('¿Hoy se cena después del ensayo?', APP_SOURCE)
        self.assertIn('"cena_proxima", usuario_actual, "encuesta_cena_actual"', APP_SOURCE)
        self.assertIn('"ensayo_proximo", usuario_actual, "encuesta_ensayo_actual"', APP_SOURCE)
        self.assertIn('encuesta_id in {"ensayo_proximo", "cena_proxima"}', APP_SOURCE)
        self.assertIn('ciclo_esperado != ciclo_target', APP_SOURCE)
        bloque = APP_SOURCE.split('if mostrar_cena:', 1)[1].split(
            'if st.button("Consultar historial de ensayos"', 1
        )[0]
        self.assertLess(bloque.index('¿Hoy se cena después del ensayo?'),
                        bloque.index('mostrar_puntuacion_safarers(usuario_actual)'))
        self.assertIn('mostrar_cena = ensayo_info["ciclo_id"] == ensayo_visible["ciclo_id"]', APP_SOURCE)

    def test_vote_upsert_resolves_user_inside_one_statement(self):
        vote_section = STORAGE_SOURCE.split('def guardar_voto', 1)[1].split(
            'def obtener_o_crear_plan_ensayo', 1
        )[0]
        self.assertIn('select %s, %s, id, %s', vote_section)
        self.assertNotIn('self._user_id(cursor, usuario)', vote_section)


if __name__ == "__main__":
    unittest.main()
