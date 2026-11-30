import json
from pathlib import Path
from html import escape
import requests
import folium
import streamlit as st
import pandas as pd
from streamlit_folium import st_folium
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

URL = 'https://backend.appcidades.com.br/transportepublico/via/linha/{linha}/veiculos/posicoes'
HEADERS = {
    'accept': '*/*',
    'cidade': 'sao_joao_del_rei_mg',
    'cache-control': 'no-cache, no-store',
    'origin': 'https://saojoaodelreimg.appcidades.com.br',
    'referer': 'https://saojoaodelreimg.appcidades.com.br/',
}
CENTRO = [-21.135, -44.261]
CORES = ['blue', 'red', 'green', 'purple', 'orange', 'darkblue', 'darkgreen', 'darkred', 'cadetblue', 'pink', 'black', 'lightblue']

def carregar_linhas(caminho):
    with open(caminho, encoding='utf-8') as arquivo:
        dados = json.load(arquivo)
    return {item['linha']['id']: {'descricao': item['linha']['descricao'], 'destino': (item['linha'].get('destinoB') or {}).get('nome') or 'Não informado'} for item in dados}



def consultar(linha):
    resposta = requests.get(URL.format(linha=linha), headers=HEADERS, timeout=15)
    resposta.raise_for_status()
    return resposta.json()


def extrair(objeto, linha):
    registros = []
    if isinstance(objeto, list):
        for item in objeto:
            registros.extend(extrair(item, linha))
    elif isinstance(objeto, dict):
        campos = {str(k).lower(): v for k, v in objeto.items()}
        def campo(*nomes):
            return next((campos[n] for n in nomes if n in campos and campos[n] is not None), None)
        lat = campo('latitude', 'lat')
        lon = campo('longitude', 'lon', 'lng', 'long')
        try:
            lat, lon = float(lat), float(lon)
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                registros.append({'linha': linha, 'veiculo': campo('veiculo', 'idveiculo', 'veiculoid', 'prefixo', 'placa', 'id'), 'latitude': lat, 'longitude': lon, 'data_posicao': campo('datahora', 'timestamp', 'data', 'updatedat')})
        except (TypeError, ValueError):
            pass
        if not registros:
            for valor in objeto.values():
                if isinstance(valor, (dict, list)):
                    registros.extend(extrair(valor, linha))
    return registros


def coletar(linha):
    try:
        bruto = consultar(linha)
        return linha, extrair(bruto, linha), bruto, None
    except (requests.RequestException, ValueError) as erro:
        return linha, [], None, str(erro)


st.set_page_config(page_title='Monitor de ônibus', layout='wide')
st.title('Monitor de ônibus — São João del-Rei')
try:
    catalogo = carregar_linhas(Path(__file__).with_name('resposta.json'))
except (OSError, ValueError, KeyError, TypeError) as erro:
    st.error(f'Não foi possível carregar resposta.json: {erro}')
    st.stop()

ids = sorted(catalogo, key=lambda i: (catalogo[i]['descricao'], i))
def rotulo(i):
    return f"{catalogo[i]['descricao']} — {catalogo[i]['destino']} (ID {i})"

st.sidebar.header('Linhas de ônibus')
busca = st.sidebar.text_input('Pesquisar descrição, destino ou ID')
visiveis = [i for i in ids if busca.casefold() in rotulo(i).casefold()]
if 'selecionadas' not in st.session_state:
    st.session_state.selecionadas = [6] if 6 in ids else []
# Aplicar remoções antes de instanciar o widget (rerun completo).
pendentes = st.session_state.pop('monitor_remover', [])
if pendentes:
    st.session_state.selecionadas = [i for i in st.session_state.selecionadas if i not in pendentes]
if st.sidebar.button('Selecionar todas'):
    st.session_state.selecionadas = ids.copy()
if st.sidebar.button('Limpar seleção'):
    st.session_state.selecionadas = []
# A pesquisa filtra a lista de opções sem remover linhas já selecionadas.
opcoes = [i for i in ids if i in visiveis or i in st.session_state.selecionadas]
linhas = st.sidebar.multiselect('Linhas a exibir', opcoes, format_func=rotulo, key='selecionadas')
intervalo = st.sidebar.slider('Intervalo entre consultas (segundos)', min_value=2, max_value=120, value=30, step=1)
st.sidebar.caption(f'{len(linhas)} de {len(ids)} linhas selecionadas')
with st.expander(f'Catálogo completo — {len(ids)} linhas'):
    st.dataframe(pd.DataFrame([{'ID': i, 'Descrição': catalogo[i]['descricao'], 'Destino': catalogo[i]['destino']} for i in ids]), hide_index=True)
if not linhas:
    st.info('Nenhuma linha selecionada. Selecione uma linha para iniciar ou retomar o monitoramento.')


# A visualização é individual para cada sessão do Streamlit.
if 'monitor_zoom' not in st.session_state:
    st.session_state.monitor_zoom = 13
if 'monitor_centro' not in st.session_state:
    st.session_state.monitor_centro = CENTRO.copy()


def guardar_visualizacao():
    estado = st.session_state.get('mapa') or {}
    zoom = estado.get('zoom')
    centro = estado.get('center')
    if isinstance(zoom, (int, float)) and 0 <= zoom <= 22:
        st.session_state.monitor_zoom = zoom
    if isinstance(centro, dict):
        lat, lon = centro.get('lat'), centro.get('lng')
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                st.session_state.monitor_centro = [lat, lon]


@st.fragment(run_every=intervalo if linhas else None)
def painel():
    # Reutilizar o ciclo que causou a remoção no rerun completo, sem nova consulta.
    resultados = st.session_state.pop('monitor_ciclo_remocao', None)
    if resultados is None:
        if linhas:
            with ThreadPoolExecutor(max_workers=min(4, len(linhas))) as executor:
                resultados = list(executor.map(coletar, linhas))
            st.session_state.monitor_hora = datetime.now().astimezone().isoformat(timespec='seconds')
            removidas = [linha for linha, registros, _, erro in resultados
                         if erro is None and not registros]
            if removidas:
                st.session_state.monitor_remover = removidas
                st.session_state.monitor_ciclo_remocao = resultados
                st.rerun(scope='app')
        else:
            resultados = []
    # Manter o diagnóstico das remoções disponível mesmo nos ciclos seguintes.
    historico = st.session_state.setdefault('monitor_removidas', {})
    for linha, registros, bruto, erro in resultados:
        if erro is None and not registros and linha not in linhas:
            historico[linha] = {'hora': st.session_state.get('monitor_hora', '—'), 'bruto': bruto}
        elif linha in linhas:
            historico.pop(linha, None)

    dados = [{**r, **catalogo[linha]} for linha, registros, _, _ in resultados for r in registros if linha in linhas]
    mapa = folium.Map(location=CENTRO, zoom_start=13, control_scale=True)
    for i, (linha, registros, bruto, erro) in enumerate(resultados):
        if linha not in linhas:
            continue
        grupo = folium.FeatureGroup(name=escape(rotulo(linha)) + f' ({len(registros)} posições)')
        for r in registros:
            texto = f"<b>{escape(catalogo[linha]['descricao'])}</b><br>Destino: {escape(catalogo[linha]['destino'])}<br>ID: {linha}<br>Veículo: {escape(str(r['veiculo']))}<br>Data da posição: {escape(str(r['data_posicao']))}"
            folium.Marker([r['latitude'], r['longitude']], popup=folium.Popup(texto, max_width=300), tooltip=escape(rotulo(linha)), icon=folium.Icon(color=CORES[ids.index(linha) % len(CORES)], icon='bus', prefix='fa')).add_to(grupo)
        grupo.add_to(mapa)
    folium.LayerControl().add_to(mapa)
    st.metric('Posições retornadas', len(dados))
    st.caption('Última consulta: ' + st.session_state.get('monitor_hora', 'Ainda não realizada'))
    # center e zoom são atualizados sem alterar a configuração inicial do mapa.
    st_folium(
        mapa, height=600, use_container_width=True,
        returned_objects=['zoom', 'center'], key='mapa',
        center=tuple(st.session_state.monitor_centro),
        zoom=st.session_state.monitor_zoom,
        on_change=guardar_visualizacao,
    )
    st.dataframe(pd.DataFrame(dados), use_container_width=True)
    # Os avisos ficam abaixo do mapa e da tabela, recolhidos por padrão.
    ocorrencias = [(linha, erro) for linha, registros, _, erro in resultados
                   if erro or not registros]
    with st.expander(f'Avisos e ocorrências das consultas ({len(ocorrencias)})', expanded=False):
        if not ocorrencias:
            st.success('Nenhuma ocorrência na última consulta.')
        for linha, erro in ocorrencias:
            if erro:
                st.warning(f'{rotulo(linha)}: {erro}')
            else:
                st.info(f'{rotulo(linha)}: nenhuma posição reconhecida; consulte o JSON bruto.')
    with st.expander(f'Linhas removidas automaticamente ({len(historico)})', expanded=False):
        st.caption('Estas linhas podem ser selecionadas novamente na barra lateral.')
        for linha, info in historico.items():
            st.write(f'{rotulo(linha)} — nenhuma posição reconhecida em {info["hora"]}.')
            st.json(info['bruto'])
    with st.expander('Respostas originais da API', expanded=False):
        for linha, _, bruto, erro in resultados:
            st.write(f'Linha {linha}')
            if erro:
                st.write(erro)
            else:
                st.json(bruto)


painel()
