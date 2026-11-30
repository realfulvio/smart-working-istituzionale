"""5.0.4 – correzioni dalla revisione del 30/11/2026: giornata dimenticata, eventi fuori dal periodo Avvia→Chiudi,
giorni intermedi senza attività, «oggi concluso», promemoria, collector che non risponde, salvataggi su Windows."""
import datetime as dt
import json
import os
from types import SimpleNamespace

import pytest

from aggregatore import aggrega
from aggregatore.modelli import parse_records
from applicazione.area_notifica import promemoria
from applicazione.servizio import Servizio
from collector import giornata as cg
from collector import stato as mod_stato
from collector.registro import Registro
from collector.stato import FUSO, Stato

TZ = FUSO()
VEN, SAB, DOM, LUN = (dt.date(2026, 11, d) for d in (27, 28, 29, 30))


def T(giorno, hm):
    h, m = map(int, hm.split(":"))
    return dt.datetime.combine(giorno, dt.time(h, m), TZ)


class Orologio:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def ambiente(tmp_path, monkeypatch):
    oro = Orologio(T(VEN, "08:00"))
    monkeypatch.setattr(cg, "_adesso", oro)
    imp = {"modalita": "collector", "server_ai": str(tmp_path / "x"), "modelli_ai": str(tmp_path / "m"),
           "cache_ai": str(tmp_path / "c"), "thread_ai": 2, "profilo_ai": None, "cartella_pdf": str(tmp_path / "pdf"),
           "profili_siti": [], "estensione_browser": False, "filigrana_pdf": None, "promemoria_chiusura": "19:30"}
    s = Servizio(str(tmp_path / "base"), imp, adesso=oro)
    s.registra_informativa("Prova Sintetica (ESEMPIO)", "Ufficio")
    cg.avvia(s.p, presa_visione=True, lancia=False)        # senza processo di raccolta: gli eventi li scrive il test
    return s, oro, Registro(s.p)


def _fasce_attive(path):
    doc = json.load(open(path, encoding="utf-8"))
    return [f["ora"] for f in doc["fasce"] if f["stato"] == "attivita_rilevata"], doc


# ------------------------------------------------------------------ eventi fuori dal periodo della giornata
def _raw(*righe):
    meta = {"tipo": "meta", "giorno": "2026-11-27", "fuso": "Europe/Rome", "modalita": "collector", "dipendente": {},
            "postazione": {}, "versioni": {"collector": "t", "aggregatore": "t"},
            "copertura_fonti": {"sessione": "completa", "attivita": "completa", "app": "completa",
                                "rete": "non_disponibile", "browser": "non_installato"},
            "stato_iniziale_sessione": "sconosciuta"}
    return parse_records([meta] + [dict(r) for r in righe])


def test_evidenze_dopo_chiudi_e_prima_di_avvia_scartate():
    inp = _raw({"tipo": "attivita", "ts": "2026-11-27T08:05:00+01:00"},
               {"tipo": "sessione", "ts": "2026-11-27T09:00:00+01:00", "evento": "avvio_raccolta"},
               {"tipo": "attivita", "ts": "2026-11-27T09:05:00+01:00"},
               {"tipo": "sessione", "ts": "2026-11-27T12:00:00+01:00", "evento": "fine_raccolta"},
               {"tipo": "attivita", "ts": "2026-11-27T17:05:00+01:00"},
               {"tipo": "sessione", "ts": "2026-11-27T17:06:00+01:00", "evento": "blocco"})
    doc = aggrega.aggregate(inp)
    attive = [f["ora"] for f in doc["fasce"] if f["stato"] == "attivita_rilevata"]
    assert attive == ["09:00"]
    assert doc["totali"]["rilevati"]["ultima_attivita"] == "09:15"
    assert not any(f["stato"] == "sessione_bloccata" for f in doc["fasce"])
    assert any("fuori dal periodo della giornata" in a for a in doc["avvisi"])


def test_senza_avvio_raccolta_nessun_filtro():
    """Formati M1 / dati di prova senza i pulsanti: nessun evento scartato."""
    doc = aggrega.aggregate(_raw({"tipo": "attivita", "ts": "2026-11-27T08:05:00+01:00"}))
    assert [f["ora"] for f in doc["fasce"] if f["stato"] == "attivita_rilevata"] == ["08:00"]


def test_evento_nello_stesso_secondo_di_chiudi_resta():
    doc = aggrega.aggregate(_raw({"tipo": "sessione", "ts": "2026-11-27T09:00:00+01:00", "evento": "avvio_raccolta"},
                                 {"tipo": "attivita", "ts": "2026-11-27T09:00:00+01:00"},
                                 {"tipo": "sessione", "ts": "2026-11-27T09:00:00+01:00", "evento": "fine_raccolta"}))
    assert [f["ora"] for f in doc["fasce"] if f["stato"] == "attivita_rilevata"] == ["09:00"]


# ------------------------------------------------------------------------------- giornata dimenticata
def test_proposta_usa_l_ultima_attivita_registrata(ambiente):
    s, oro, reg = ambiente
    reg.scrivi("attivita", T(VEN, "09:10"))
    reg.scrivi("app", T(VEN, "17:47"), exe="WINWORD.EXE")
    oro.t = T(LUN, "08:30")
    st = s.stato()
    assert st["precedente_aperto"]["giorno"] == VEN.isoformat()
    pr = s.proposta_chiusura_precedente()
    assert pr["ultima_attivita"].startswith("2026-11-27T17:47")
    assert pr["fine_proposta"].startswith("2026-11-27T18:00")     # fine della fascia dell'ultimo segnale


def test_chiusura_all_ora_scelta_un_solo_resoconto_senza_eventi_successivi(ambiente):
    s, oro, reg = ambiente
    reg.scrivi("attivita", T(VEN, "09:10"))
    reg.scrivi("attivita", T(VEN, "21:10"))       # processo di raccolta rimasto acceso dopo la fine del lavoro
    reg.scrivi("attivita", T(LUN, "08:05"))
    oro.t = T(LUN, "08:30")
    r = s.chiudi(T(VEN, "18:00"))
    assert [g["giorno"] for g in r["giorni"]] == [VEN.isoformat()]
    attive, _ = _fasce_attive(r["json"])
    assert attive == ["09:00"]
    assert s.stato()["da_confermare"] == [VEN.isoformat()]
    # la nuova giornata di lunedì non riceve gli eventi del processo rimasto acceso prima di «Avvia»
    oro.t = T(LUN, "09:00")
    cg.avvia(s.p, lancia=False)
    reg.scrivi("attivita", T(LUN, "09:20"))
    oro.t = T(LUN, "12:00")
    r2 = s.chiudi()
    attive2, _ = _fasce_attive(r2["json"])
    assert attive2 == ["09:15"]


def test_chiusura_adesso_salta_i_giorni_intermedi_senza_attivita(ambiente):
    s, oro, reg = ambiente
    reg.scrivi("attivita", T(VEN, "09:10"))
    reg.scrivi("sessione", T(VEN, "18:00"), evento="blocco")
    reg.scrivi("attivita", T(LUN, "08:05"))
    oro.t = T(LUN, "08:30")
    r = s.chiudi()
    assert [g["giorno"] for g in r["giorni"]] == [VEN.isoformat(), LUN.isoformat()]
    assert r["giorni_senza_attivita"] == [SAB.isoformat(), DOM.isoformat()]
    assert s.stato()["da_confermare"] == [VEN.isoformat(), LUN.isoformat()]
    # lo stato a mezzanotte di lunedì arriva comunque dai giorni saltati (sessione bloccata da venerdì)
    _, doc = _fasce_attive(r["giorni"][1]["json"])
    assert doc["fasce"][0]["stato"] == "sessione_bloccata"
    # retention: anche il giorno successivo della giornata è marcato
    assert os.path.exists(os.path.join(s.p.base, "retention", f"{LUN.isoformat()}.json"))


# ------------------------------------------------------------------------------------- oggi concluso
def test_oggi_concluso_non_dipende_dal_pdf_nella_cartella(ambiente, monkeypatch):
    s, oro, reg = ambiente
    reg.scrivi("attivita", T(VEN, "09:10"))
    oro.t = T(VEN, "12:00")
    s.chiudi()
    g = VEN.isoformat()
    s.genera(g, usa_ai=False)
    out = s.conferma(g, True)
    os.remove(out["pdf"])                              # il dipendente sposta il PDF altrove
    st = s.stato()
    assert st["oggi_concluso"] is True and g not in st["da_confermare"]
    assert s.resoconti_salvati()[0]["pdf"] is None     # «Ricrea PDF» da Resoconti salvati


# ------------------------------------------------------------------------------------------ promemoria
def test_promemoria_serale_e_giornata_precedente():
    st = {"fase": "in_corso", "giorno": "2026-11-30", "avvio": "2026-11-30T08:00:00+01:00"}
    assert promemoria(st, T(LUN, "19:29"), "19:30", set()) is None
    p = promemoria(st, T(LUN, "19:30"), "19:30", set())
    assert p[0] == ("sera", "2026-11-30") and "08:00" in p[2]
    assert promemoria(st, T(LUN, "20:00"), "19:30", {p[0]}) is None          # una volta sola
    assert promemoria(st, T(LUN, "20:00"), None, set()) is None               # disattivato
    assert promemoria({**st, "fase": "nessuna"}, T(LUN, "20:00"), "19:30", set()) is None
    prec = promemoria({**st, "giorno": "2026-11-27"}, T(LUN, "08:30"), "19:30", set())
    assert prec[0] == ("precedente", "2026-11-27") and "27 novembre" in prec[2]


def test_promemoria_impostazione_non_valida(tmp_path):
    from applicazione.servizio import carica_impostazioni
    (tmp_path / "base").mkdir()
    (tmp_path / "base" / "impostazioni.json").write_text('{"promemoria_chiusura": "25:99"}', encoding="utf-8")
    assert carica_impostazioni(str(tmp_path / "base"), str(tmp_path / "nessuno.json"))["promemoria_chiusura"] == "19:30"


# ------------------------------------------------------------------------------ processi e salvataggi
def test_termina_processo_non_tocca_se_stesso_ne_pid_vuoti():
    assert mod_stato.termina_processo(os.getpid()) is False
    assert mod_stato.termina_processo(0) is False


def test_collector_che_non_risponde_viene_terminato(ambiente, monkeypatch):
    s, oro, reg = ambiente
    st = Stato(s.p)
    terminati = []
    monkeypatch.setattr(Stato, "demone_attivo", lambda self: True)
    monkeypatch.setattr(cg, "_attendi_fine", lambda st, secondi=30: False)
    monkeypatch.setattr(mod_stato, "termina_processo", lambda pid: terminati.append(pid) or True)
    mod_stato._scrivi_json(st.f_demone, {"in_esecuzione": True, "pid": 424242})
    oro.t = T(VEN, "10:00")
    cg.pausa(s.p)
    assert terminati == [424242]
    assert st.demone()["in_esecuzione"] is False
    assert st.giornata()["fase"] == "in_pausa"


def test_sostituisci_riprova_se_il_file_e_occupato(tmp_path, monkeypatch):
    dest, tmp = tmp_path / "giornata.json", tmp_path / "giornata.json.tmp"
    tmp.write_text("{}", encoding="utf-8")
    vero, chiamate = os.replace, []

    def occupato(a, b):
        chiamate.append(1)
        if len(chiamate) < 3:
            raise PermissionError(13, "file in uso")
        vero(a, b)
    monkeypatch.setattr(mod_stato.os, "replace", occupato)
    monkeypatch.setattr(mod_stato.time, "sleep", lambda s: None)
    mod_stato.sostituisci(str(tmp), str(dest))
    assert len(chiamate) == 3 and dest.read_text(encoding="utf-8") == "{}"


def test_rotella_touchpad_nell_app():
    pytest.importorskip("tkinter")
    from applicazione.tema import scatti_rotella
    assert scatti_rotella(SimpleNamespace(delta=-30, num=None)) == 1
    assert scatti_rotella(SimpleNamespace(delta=40, num=None)) == -1
    assert scatti_rotella(SimpleNamespace(delta=-240, num=None)) == 2
