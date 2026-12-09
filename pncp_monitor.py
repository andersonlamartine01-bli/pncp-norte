#!/usr/bin/env python3
"""Robô de consulta ao PNCP para o monitor de licitações.

Roda no GitHub Actions (rede do GitHub, que o PNCP aceita) e grava os
resultados em dados/, para a tarefa agendada do Claude ler pela nuvem.

Saídas:
  dados/ultimo.json                    -> resultado mais recente (sempre sobrescrito)
  dados/AAAA-MM-DD/resultado.json      -> histórico do dia
  dados/editais/<controle>/<arquivo>.txt  -> texto dos editais/TR dos processos do ramo
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

import requests

BASE_CONSULTA = "https://pncp.gov.br/api/consulta/v1"
BASE_PNCP = "https://pncp.gov.br/api/pncp/v1"
TZ_MANAUS = dt.timezone(dt.timedelta(hours=-4))
RAIZ = os.path.dirname(os.path.abspath(__file__))

S = requests.Session()
S.headers.update({"User-Agent": "monitor-licitacoes/1.0 (+github actions)", "Accept": "application/json"})

ERROS = []


def norm(t):
    t = unicodedata.normalize("NFD", (t or "").lower())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


def compila(palavras):
    partes = []
    for p in palavras:
        p = re.escape(norm(p))
        partes.append(r"\b" + p + r"\b" if len(p) <= 4 else p)
    return re.compile("|".join(partes))


def get(url, params=None, tentativas=4, binario=False):
    """GET com novas tentativas (429/5xx/timeout). Retorna None em caso de falha definitiva."""
    ultimo = ""
    for i in range(tentativas):
        try:
            r = S.get(url, params=params, timeout=40)
            if r.status_code == 204:
                return {} if not binario else b""
            if r.status_code == 200:
                return r.content if binario else r.json()
            ultimo = f"HTTP {r.status_code}"
            if r.status_code not in (429, 500, 502, 503, 504):
                break
        except Exception as e:  # noqa: BLE001
            ultimo = type(e).__name__ + ": " + str(e)[:150]
        time.sleep(5 * (i + 1))
    ERROS.append({"url": url, "params": params, "erro": ultimo, "tentativas": tentativas})
    return None


def varredura(tipo, uf, mod, d_ini, d_fim):
    """tipo = 'publicacao' ou 'atualizacao'. Percorre todas as páginas."""
    regs, pagina, total_pag, ok = [], 1, 1, True
    while pagina <= total_pag:
        j = get(f"{BASE_CONSULTA}/contratacoes/{tipo}", {
            "dataInicial": d_ini, "dataFinal": d_fim, "codigoModalidadeContratacao": mod,
            "uf": uf, "pagina": pagina, "tamanhoPagina": 50})
        if j is None:
            ok = False
            break
        total_pag = j.get("totalPaginas") or 0
        regs.extend(j.get("data") or [])
        print(f"  {tipo} {uf}/{mod} pág {pagina}/{total_pag}: {len(j.get('data') or [])} registros", flush=True)
        pagina += 1
        time.sleep(0.5)
    return {"tipo": tipo, "uf": uf, "mod": mod, "ok": ok, "registros": regs}


def resumo_reg(x):
    o = x.get("orgaoEntidade") or {}
    u = x.get("unidadeOrgao") or {}
    ctrl = x.get("numeroControlePNCP") or ""
    cnpj = o.get("cnpj") or ""
    ano = x.get("anoCompra")
    seq = x.get("sequencialCompra")
    return {
        "controle": ctrl, "cnpj": cnpj, "ano": ano, "seq": seq,
        "link_pncp": f"https://pncp.gov.br/app/editais/{cnpj}/{ano}/{seq}" if cnpj else "",
        "orgao": o.get("razaoSocial"), "unidade": u.get("nomeUnidade"),
        "municipio": u.get("municipioNome"), "uf": u.get("ufSigla"),
        "modalidade": x.get("modalidadeNome"), "numero": f"{x.get('numeroCompra')}/{ano}",
        "processo": x.get("processo"), "objeto": x.get("objetoCompra"),
        "info_complementar": x.get("informacaoComplementar"),
        "valor_estimado": x.get("valorTotalEstimado"), "srp": x.get("srp"),
        "situacao": x.get("situacaoCompraNome"),
        "publicacao_pncp": x.get("dataPublicacaoPncp"), "atualizacao": x.get("dataAtualizacao"),
        "abertura_propostas": x.get("dataAberturaProposta"),
        "encerramento_propostas": x.get("dataEncerramentoProposta"),
        "link_sistema_origem": x.get("linkSistemaOrigem"),
        "amparo_legal": (x.get("amparoLegal") or {}).get("nome"),
    }


def itens(cnpj, ano, seq):
    j = get(f"{BASE_PNCP}/orgaos/{cnpj}/compras/{ano}/{seq}/itens", {"pagina": 1, "tamanhoPagina": 500})
    if j is None:
        return None
    lista = j if isinstance(j, list) else (j.get("data") or [])
    return [{
        "numero": i.get("numeroItem"), "descricao": i.get("descricao"), "quantidade": i.get("quantidade"),
        "unidade": i.get("unidadeMedida"), "valor_unitario": i.get("valorUnitarioEstimado"),
        "valor_total": i.get("valorTotal"), "beneficio_me_epp": i.get("tipoBeneficioNome"),
        "criterio": i.get("criterioJulgamentoNome"), "situacao": i.get("situacaoCompraItemNome"),
    } for i in lista]


def arquivos(cnpj, ano, seq):
    j = get(f"{BASE_PNCP}/orgaos/{cnpj}/compras/{ano}/{seq}/arquivos")
    if j is None:
        return None
    lista = j if isinstance(j, list) else (j.get("data") or [])
    return [{
        "seq": a.get("sequencialDocumento"), "titulo": a.get("titulo"),
        "tipo": a.get("tipoDocumentoNome"), "data": a.get("dataPublicacaoPncp"),
        "url": a.get("url") or a.get("uri"), "ativo": a.get("statusAtivo"),
    } for a in lista]


def historico(cnpj, ano, seq):
    j = get(f"{BASE_PNCP}/orgaos/{cnpj}/compras/{ano}/{seq}/historico")
    if j is None:
        return None
    lista = j if isinstance(j, list) else (j.get("data") or [])
    return lista


def registro(cnpj, ano, seq):
    return get(f"{BASE_CONSULTA}/orgaos/{cnpj}/compras/{ano}/{seq}")


def baixa_texto(controle, arq, max_mb):
    """Baixa o PDF e salva o texto (pdftotext). Retorna caminho relativo ou motivo da falha."""
    url = arq.get("url")
    if not url:
        return {"ok": False, "motivo": "sem URL"}
    conteudo = get(url, binario=True, tentativas=3)
    if conteudo is None:
        return {"ok": False, "motivo": "download falhou"}
    if len(conteudo) > max_mb * 1024 * 1024:
        return {"ok": False, "motivo": f"arquivo maior que {max_mb} MB"}
    pasta = os.path.join(RAIZ, "dados", "editais", re.sub(r"[^0-9A-Za-z-]", "_", controle))
    os.makedirs(pasta, exist_ok=True)
    nome = re.sub(r"[^0-9A-Za-z._-]+", "_", f"{arq.get('seq')}_{arq.get('titulo') or 'documento'}")[:80]
    bruto = os.path.join(pasta, nome + ".bin")
    with open(bruto, "wb") as f:
        f.write(conteudo)
    destino = os.path.join(pasta, nome + ".txt")
    if conteudo[:4] == b"%PDF":
        subprocess.run(["pdftotext", "-layout", bruto, destino], check=False)
    elif conteudo[:2] == b"PK":  # zip/docx: extrai PDFs internos
        import zipfile, io  # noqa: E401
        textos = []
        try:
            with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
                for n in z.namelist():
                    if n.lower().endswith(".pdf"):
                        tmp = os.path.join(pasta, "tmp.pdf")
                        with open(tmp, "wb") as f:
                            f.write(z.read(n))
                        out = subprocess.run(["pdftotext", "-layout", tmp, "-"], capture_output=True, text=True)
                        textos.append(f"===== {n} =====\n{out.stdout}")
                        os.remove(tmp)
                    elif n.endswith("word/document.xml"):
                        xml = z.read(n).decode("utf-8", "ignore")
                        textos.append(re.sub(r"<[^>]+>", " ", xml))
        except Exception as e:  # noqa: BLE001
            textos.append(f"[falha ao abrir zip: {e}]")
        with open(destino, "w") as f:
            f.write("\n".join(textos))
    else:
        os.remove(bruto)
        return {"ok": False, "motivo": "formato não reconhecido"}
    os.remove(bruto)
    tam = os.path.getsize(destino) if os.path.exists(destino) else 0
    if tam < 200:
        return {"ok": False, "motivo": "PDF sem texto (provavelmente imagem/escaneado)", "arquivo": os.path.relpath(destino, RAIZ)}
    return {"ok": True, "arquivo": os.path.relpath(destino, RAIZ), "bytes": tam}


def main():
    cfg = json.load(open(os.path.join(RAIZ, "config.json")))
    agora = dt.datetime.now(TZ_MANAUS)
    dias = int(os.environ.get("DIAS") or cfg.get("dias_retroativos", 4))
    d_ini = os.environ.get("DATA_INICIAL") or (agora - dt.timedelta(days=dias)).strftime("%Y%m%d")
    d_fim = os.environ.get("DATA_FINAL") or agora.strftime("%Y%m%d")
    re_ramo = compila(cfg["palavras_ramo"])
    re_gen = compila(cfg["palavras_genericas"])
    print(f"Período {d_ini} a {d_fim}", flush=True)

    # 0) Teste de conexão: se o PNCP não responder, registra e encerra logo
    teste = get(f"{BASE_CONSULTA}/orgaos/04312641000132/compras/2026/65", tentativas=3)
    if teste is None:
        print("PNCP NÃO RESPONDEU ao GitHub:", ERROS[-1], flush=True)
        os.makedirs(os.path.join(RAIZ, "dados"), exist_ok=True)
        with open(os.path.join(RAIZ, "dados", "ultimo.json"), "w") as f:
            json.dump({"gerado_em_manaus": agora.isoformat(), "periodo": {"dataInicial": d_ini, "dataFinal": d_fim},
                       "falha_total": "PNCP não respondeu à conexão do GitHub", "erros": ERROS}, f, ensure_ascii=False, indent=1)
        sys.exit(3)
    print("Conexão com o PNCP OK", flush=True)

    # 1) Varreduras (publicação e atualização) – 4 UFs x 4 modalidades x 2 tipos
    jobs = [(t, uf, m) for t in ("publicacao", "atualizacao") for uf in cfg["ufs"] for m in cfg["modalidades"]]
    with ThreadPoolExecutor(max_workers=4) as ex:
        res = list(ex.map(lambda a: varredura(a[0], a[1], a[2], d_ini, d_fim), jobs))
    # 2ª chance para as combinações que falharam
    for i, r in enumerate(res):
        if not r["ok"]:
            time.sleep(10)
            res[i] = varredura(r["tipo"], r["uf"], r["mod"], d_ini, d_fim)

    cobertura = [{"tipo": r["tipo"], "uf": r["uf"], "mod": r["mod"], "ok": r["ok"], "registros": len(r["registros"])} for r in res]
    vistos, ramo, genericos = {}, [], []
    for r in res:
        for x in r["registros"]:
            c = x.get("numeroControlePNCP")
            if not c:
                continue
            item = vistos.get(c)
            if item is None:
                item = resumo_reg(x)
                item["achado_em"] = []
                vistos[c] = item
            if r["tipo"] not in item["achado_em"]:
                item["achado_em"].append(r["tipo"])
    for item in vistos.values():
        txt = norm((item["objeto"] or "") + " " + (item["info_complementar"] or ""))
        if re_ramo.search(txt):
            item["motivo"] = "objeto"
            ramo.append(item)
        elif re_gen.search(txt):
            genericos.append(item)

    # 2) Objetos genéricos: conferir os itens
    def confere(item):
        its = itens(item["cnpj"], item["ano"], item["seq"])
        item["itens"] = its
        if its and any(re_ramo.search(norm(i.get("descricao"))) for i in its):
            item["motivo"] = "itens"
            return item
        return None
    with ThreadPoolExecutor(max_workers=4) as ex:
        ramo += [i for i in ex.map(confere, genericos) if i]

    # 3) Detalhes dos processos do ramo com propostas abertas
    hoje_iso = agora.strftime("%Y-%m-%dT%H:%M:%S")
    for item in ramo:
        aberto = (item.get("encerramento_propostas") or "9999") >= hoje_iso
        item["propostas_abertas"] = aberto
        if not aberto:
            continue
        if "itens" not in item:
            item["itens"] = itens(item["cnpj"], item["ano"], item["seq"])
        item["arquivos"] = arquivos(item["cnpj"], item["ano"], item["seq"])
        item["historico"] = historico(item["cnpj"], item["ano"], item["seq"])
        if cfg.get("baixar_editais") and item["arquivos"]:
            for a in item["arquivos"]:
                if a.get("ativo") is False:
                    continue
                a["texto"] = baixa_texto(item["controle"], a, cfg.get("max_mb_por_arquivo", 25))

    # 4) RADAR e acompanhados: registro + histórico + arquivos
    def detalhe(p):
        reg = registro(p["cnpj"], p["ano"], p["seq"])
        return {
            **p, "link_pncp": f"https://pncp.gov.br/app/editais/{p['cnpj']}/{p['ano']}/{p['seq']}",
            "consulta_ok": reg is not None,
            "registro": resumo_reg(reg) if reg else None,
            "historico": historico(p["cnpj"], p["ano"], p["seq"]),
            "arquivos": arquivos(p["cnpj"], p["ano"], p["seq"]),
        }
    radar = [detalhe(p) for p in cfg.get("radar", [])]

    # Acompanhamento automático: todo processo do ramo encontrado fica na lista
    # até 10 dias depois do encerramento das propostas.
    arq_acomp = os.path.join(RAIZ, "dados", "acompanhamento.json")
    lista = {p["controle"]: p for p in (json.load(open(arq_acomp)) if os.path.exists(arq_acomp) else [])}
    for p in cfg.get("acompanhados", []):
        c = f"{p['cnpj']}-1-{int(p['seq']):06d}/{p['ano']}"
        lista.setdefault(c, {"controle": c, **p})
    for i in ramo:
        if i.get("propostas_abertas"):
            lista.setdefault(i["controle"], {"controle": i["controle"], "nome": f"{i['orgao']} {i['numero']}",
                                             "cnpj": i["cnpj"], "ano": i["ano"], "seq": i["seq"]})
    limite = (agora - dt.timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S")
    acomp = []
    for c, p in list(lista.items()):
        d = detalhe(p)
        enc = ((d.get("registro") or {}).get("encerramento_propostas")) or p.get("encerramento") or "9999"
        p["encerramento"] = enc
        if d["consulta_ok"] and enc < limite:
            lista.pop(c)
            continue
        acomp.append(d)
    with open(arq_acomp, "w") as f:
        json.dump(list(lista.values()), f, ensure_ascii=False, indent=1)

    saida = {
        "gerado_em_manaus": agora.isoformat(),
        "periodo": {"dataInicial": d_ini, "dataFinal": d_fim},
        "resumo": {
            "combinacoes_ok": sum(1 for c in cobertura if c["ok"]),
            "combinacoes_total": len(cobertura),
            "registros_publicacao": sum(c["registros"] for c in cobertura if c["tipo"] == "publicacao"),
            "registros_atualizacao": sum(c["registros"] for c in cobertura if c["tipo"] == "atualizacao"),
            "registros_unicos": len(vistos),
            "processos_ramo": len(ramo),
            "processos_ramo_abertos": sum(1 for i in ramo if i.get("propostas_abertas")),
            "genericos_conferidos": len(genericos),
            "radar_ok": sum(1 for p in radar if p["consulta_ok"]), "radar_total": len(radar),
            "acompanhados_ok": sum(1 for p in acomp if p["consulta_ok"]), "acompanhados_total": len(acomp),
            "erros": len(ERROS),
        },
        "cobertura": cobertura,
        "processos_ramo": sorted(ramo, key=lambda i: i.get("encerramento_propostas") or "9999"),
        "radar": radar,
        "acompanhados": acomp,
        "erros": ERROS,
    }
    os.makedirs(os.path.join(RAIZ, "dados", agora.strftime("%Y-%m-%d")), exist_ok=True)
    for caminho in (os.path.join(RAIZ, "dados", "ultimo.json"),
                    os.path.join(RAIZ, "dados", agora.strftime("%Y-%m-%d"), "resultado.json")):
        with open(caminho, "w") as f:
            json.dump(saida, f, ensure_ascii=False, indent=1)
    print(json.dumps(saida["resumo"], ensure_ascii=False, indent=1))
    # Falha total (nenhuma combinação lida) => sai com erro para o GitHub avisar
    if saida["resumo"]["combinacoes_ok"] == 0:
        sys.exit(2)


if __name__ == "__main__":
    main()
