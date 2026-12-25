"""Resumeable Translate -> RO design/publication -> EN design/publication.

RO se publica PRIMUL: scripturile de design EN (imaginea articolului si a cardului din
categorie) citesc imaginea din fisierul RO echivalent din Principal 2022/ro, iar acel fisier
are imaginea abia dupa ce a trecut prin designul RO. Fisierele EN asteapta intre timp intr-un
folder de rezerva, ca sa nu se amestece cu cele RO in c:/Folder1/fisiere_html.
"""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
from urllib.parse import unquote, urlparse
from bs4 import BeautifulSoup
from legatura_ftp import connect, remote_directory, upload_verified
from sync_ro_en_categories import category_anchor, date_cell, flag_filename, flags_bs4

APP = Path(__file__).resolve().parent
BASE = Path(r'E:\Carte\BB\17 - Site Leadership\alte\Ionel Balauta\Aryeht\Task 1 - Traduce tot site-ul\Doar Google Web\Andreea\Meditatii')
PIPE = BASE / '2023/Iulia Python'
SITE = Path(r'E:\Carte\BB\17 - Site Leadership\Principal')
NEW_SITE = SITE.with_name('Principal 2022')
INPUT = Path(r'C:\Folder1\fisiere_html')
OUTPUT = Path(r'C:\Folder1\fisiere_gata')
PENDING = APP / 'translation-publication.json'
REQUEST = APP / 'translation-request.json'
HOLD_ROOT = APP / 'translation-hold'
HOMEPAGE_INDEX_LIMIT = 15

def log(message):
    print(message, flush=True)

def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def save(state):
    temporary = PENDING.with_suffix('.tmp')
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(PENDING)

def html_files(folder):
    return {path.name: path for path in folder.glob('*.html') if path.is_file() and not path.is_symlink()}


def work_html_files():
    files = {}
    for folder in (INPUT, OUTPUT):
        if folder.resolve() != folder:
            raise RuntimeError(f'Folderul de lucru este redirecționat: {folder}')
        if not folder.exists():
            continue
        html = {path.name: path for path in folder.iterdir()
                if path.suffix.lower() in ('.html', '.htm') and not path.is_symlink() and path.is_file()}
        if html:
            files[folder.name] = html
    return files


def require_empty_work_folders():
    if work_html_files():
        raise RuntimeError('Există fișiere HTML în folderele de lucru. Apasă Translate și confirmă ștergerea lor.')


@contextmanager
def publication_lock():
    with (APP / 'translation-publication.lock').open('a+b') as lock:
        if lock.tell() == 0:
            lock.write(b'0')
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError('O traducere, publicare sau curățare rulează deja.') from None
        yield


def cleanup_confirmed_html(approval):
    if not isinstance(approval, dict) or not approval:
        raise RuntimeError('Lista de fișiere confirmate pentru ștergere lipsește.')
    with publication_lock():
        state = json.loads(PENDING.read_text(encoding='utf-8')) if PENDING.exists() else None
        if state is not None and (not isinstance(state, dict) or not state.get('complete')):
            raise RuntimeError('Există o publicare neterminată. Fișierele ei de lucru sunt păstrate.')

        files = work_html_files()
        snapshot = {folder: {name: digest(path) for name, path in entries.items()}
                    for folder, entries in files.items()}
        if approval != snapshot:
            raise RuntimeError('Lista sau conținutul fișierelor s-a schimbat. Apasă Translate pentru o nouă verificare.')

        removed = 0
        for entries in files.values():
            for path in entries.values():
                try:
                    path.unlink()
                except OSError as error:
                    raise RuntimeError(f'Fișiere șterse: {removed}. Nu pot șterge {path}: {error.strerror}') from error
                removed += 1
        return removed


def safe_name(url):
    name = unquote(urlparse(url).path).split('/')[-1]
    if not name or Path(name).name != name or not name.lower().endswith('.html') or any(c in name for c in '\\:\r\n'):
        raise RuntimeError('Nume HTML invalid: ' + name)
    return name

def category(path):
    text = path.read_text(encoding='utf-8-sig')
    soup = BeautifulSoup(text, 'html.parser')
    node = soup.select_one('td.text_dreapta')
    anchor = node.find('a', href=True) if node else None
    if not anchor:
        dates = re.search(r'<!--STARTDATES-->(.*?)<!--FINNISHDATES-->', text, re.S|re.I)
        if dates:
            anchor = BeautifulSoup(dates[1], 'html.parser').select_one('a.color-green[href], a[rel~=category][href]')
    if not anchor:
        raise RuntimeError('Nu pot identifica categoria articolului: ' + str(path))
    return safe_name(anchor['href'])

def english_category_path(ro_category):
    name = flags_bs4(ro_category.read_text(encoding='utf-8-sig')).get('en')
    if not name or name.lower() == 'index.html':
        raise RuntimeError(f'{ro_category.name}: lipsește un steag EN valid pentru categorie.')
    en_category = SITE / 'en' / name
    if not en_category.is_file():
        raise RuntimeError(f'{ro_category.name}: steagul EN indică {name}, dar categoria lipsește din Principal/en.')
    return en_category


def expected_en_categories(ro_files):
    return {english_category_path(SITE / 'ro' / category(SITE / 'ro' / name)).name for name in ro_files}


def apply_translation_metadata(pairs, output_dir, translate_month):
    updates = {}
    messages = []
    for ro_name, en_name in pairs.items():
        ro_path = SITE / 'ro' / ro_name
        ro_category = SITE / 'ro' / category(ro_path)
        en_category = english_category_path(ro_category)

        category_html = en_category.read_text(encoding='utf-8-sig')
        anchor = category_anchor(category_html, en_category.name)
        if anchor:
            href = BeautifulSoup(anchor, 'html.parser').a['href']
            if flag_filename(urlparse(href), 'en') != en_category.name:
                anchor = None
        if not anchor:
            raise RuntimeError(f'{en_category.name}: lipsește linkul categoriei în pagina EN.')

        ro_cell = date_cell(ro_path.read_text(encoding='utf-8-sig'))
        date = re.search(r'On\s+([^<]+?),\s+in\b', ro_cell[2]) if ro_cell else None
        if not date:
            raise RuntimeError(f'{ro_name}: nu pot citi data articolului RO.')
        english_date = translate_month(date[1].strip())
        en_path = output_dir / en_name
        english = en_path.read_bytes().decode('utf-8')
        en_cell = date_cell(english)
        if not en_cell:
            raise RuntimeError(f'{en_name}: lipsește celula cu data și categoria din articolul generat.')
        metadata = f'On {english_date}, in {anchor}, by Neculai Fantanaru'
        updates[en_path] = english[:en_cell.start(2)] + metadata + english[en_cell.end(2):]
        messages.append(f'{ro_name} → {en_name}: FLAGS {ro_category.name} → {en_category.name}')

    for path, html in updates.items():
        path.write_bytes(html.encode('utf-8'))
    return messages


def run_editor_pipeline(arguments):
    script = PIPE / 'TRADUCE TOT - automat.py'
    pipeline = runpy.run_path(str(script))
    script_globals = pipeline['FUNCTII']['pasul5'].__globals__
    run_script = script_globals['ruleaza_script']
    save_steps = script_globals['stare_salveaza']
    verify_export = pipeline['FUNCTII']['verificare']
    checkpoint_exists = '--reia' in arguments

    def save_translation_steps():
        nonlocal checkpoint_exists
        save_steps()
        if not checkpoint_exists:
            run = pipeline['RUN']
            save(dict(run=run['dir'], phase='translate', articles=run['stare']['fisiere'], complete=False))
            checkpoint_exists = True

    def verify_and_record_export():
        verify_export()
        run = pipeline['RUN']
        actual = checked_en_export(run['stare'])
        save(dict(run=run['dir'], phase='prepare', articles=run['stare']['fisiere'], complete=False,
                  export_hashes={name: digest(path) for name, path in actual.items()}))

    def run_script_with_safe_export(name, log_name):
        if name != pipeline['P5']:
            return run_script(name, log_name)

        log_path = Path(pipeline['RUN']['dir']) / log_name
        pipeline['log'](f'   rulez: {name}')
        try:
            with log_path.open('w', encoding='utf-8') as output, redirect_stdout(output), redirect_stderr(output):
                step_five = runpy.run_path(str(PIPE / name))['main']
                # Translate already cleared the confirmed HTML files. Skip the legacy recursive cleanup.
                step_five.__globals__['clear_backup_directory'] = require_empty_work_folders
                step_five()
        except (OSError, RuntimeError, ValueError) as error:
            raise pipeline['Oprire'](f'{name}: {error}. Vezi {log_path}') from error
        return log_path.read_text(encoding='utf-8')

    def step_four():
        try:
            translate_month = runpy.run_path(str(PIPE / pipeline['P4']))['translate_month']
            messages = apply_translation_metadata(
                pipeline['perechi_ro_en'](), Path(pipeline['OUTPUT_DIR']), translate_month)
        except (OSError, RuntimeError, ValueError) as error:
            raise pipeline['Oprire'](str(error)) from error
        (Path(pipeline['RUN']['dir']) / 'pasul4.log').write_text(
            '\n'.join(messages) + '\n', encoding='utf-8')
        for message in messages:
            pipeline['log']('   ' + message)
        pipeline['log'](f'   Pasul 4: {len(messages)} articole cu data RO și categoria din FLAGS.')

    pipeline['FUNCTII']['pasul4'] = step_four
    pipeline['FUNCTII']['verificare'] = verify_and_record_export
    script_globals['stare_salveaza'] = save_translation_steps
    script_globals['ruleaza_script'] = run_script_with_safe_export
    sys.argv = [str(script), *arguments]
    pipeline['main']()


def checked_en_export(status):
    en_articles = set(status['fisiere_en'])
    en_categories = expected_en_categories(status['fisiere'])
    allowed_en = en_articles | en_categories | {'index.html'}
    actual = html_files(INPUT)
    if set(actual) - allowed_en or not en_articles.issubset(actual):
        missing = en_articles - set(actual)
        extra = set(actual) - allowed_en
        raise RuntimeError('Fișierele EN de export nu corespund rulării. Lipsesc articole: ' + ', '.join(sorted(missing)) + '; fișiere neașteptate: ' + ', '.join(sorted(extra)) + '. Nu public nimic; verifică fisiere_html.')
    return actual


def restore_verified_files(source, target, hashes):
    for name, expected in hashes.items():
        destination = target / name
        if destination.exists() or destination.is_symlink():
            if destination.is_symlink() or not destination.is_file() or digest(destination) != expected:
                raise RuntimeError(f'Fișierul nu corespunde rulării și este păstrat: {destination}')
        else:
            original = source / name
            if not original.is_file() or digest(original) != expected:
                raise RuntimeError(f'Lipsește {destination} și nu există o copie identică în {source}.')
            temporary = destination.with_suffix(destination.suffix + '.editor-restoring')
            try:
                shutil.copyfile(original, temporary)
                if digest(temporary) != expected:
                    raise RuntimeError(f'Copiere incompletă: {destination}')
                temporary.rename(destination)
            finally:
                temporary.unlink(missing_ok=True)
            log(f'Restaurat pentru reluare: {destination}')


def initialize(prepared):
    run = Path(prepared['run'])
    status = json.loads((run/'stare.json').read_text(encoding='utf-8'))
    hashes = prepared.get('export_hashes', {})
    if hashes:
        extras = set(html_files(INPUT)) - hashes.keys()
        if extras:
            raise RuntimeError('Fișiere străine în fisiere_html: ' + ', '.join(sorted(extras)))
        restore_verified_files(SITE / 'en', INPUT, hashes)
    actual = checked_en_export(status)
    ro = set(status['fisiere'])
    ro.update(category(SITE/'ro'/name) for name in status['fisiere'])
    for name in ro:
        if not (SITE/'ro'/name).is_file():
            raise RuntimeError('Lipsește corespondentul RO: ' + name)
    state = dict(run=str(run), order='ro-first', phase='hold-en', design_done=False,
                 en_files=sorted(actual), files=sorted(actual), ro_files=sorted(ro),
                 articles=status['fisiere'], published=[], complete=False)
    save(state)
    return state

def hold_en(state):
    """Muta fisierele EN din fisiere_html intr-un folder de rezerva, ca sa se poata proiecta intai RO."""
    expected = set(state['en_files'])
    hold = Path(state.get('hold') or HOLD_ROOT / Path(state['run']).name)
    hold.mkdir(parents=True, exist_ok=True)
    state['hold'] = str(hold)
    if set(html_files(hold)) - expected:
        raise RuntimeError('Folderul de rezerva EN contine fisiere straine: ' + str(hold))
    if html_files(OUTPUT):
        raise RuntimeError('fisiere_gata conține HTML-uri din altă lucrare. Mută-le înainte de publicare.')
    hashes = state.get('en_hashes', {})
    for name in sorted(expected):
        src, dest = INPUT/name, hold/name
        if src.exists():
            if dest.exists() and digest(dest) != digest(src):
                raise RuntimeError('Fișier EN diferit în folderul de rezervă: ' + name)
            if not dest.exists():
                shutil.copyfile(src, dest)
            if digest(dest) != digest(src):
                raise RuntimeError('Copiere locală incompletă (rezervă EN): ' + name)
            hashes[name] = digest(dest)
            state['en_hashes'] = hashes
            save(state)
            src.unlink()
        elif not dest.exists():
            raise RuntimeError('Lipsește fișierul EN de export: ' + name)
    state['en_hashes'] = {name: digest(hold/name) for name in expected}
    state['phase'] = 'stage-ro'
    save(state)
    log('Fișierele EN au fost puse deoparte; proiectez și public întâi RO, apoi EN.')

def restore_en(state):
    """Aduce fisierele EN inapoi in fisiere_html dupa ce RO a fost publicat."""
    expected = set(state['en_files'])
    hold = Path(state['hold'])
    hashes = state['en_hashes']
    if set(html_files(INPUT)) - expected or html_files(OUTPUT):
        raise RuntimeError('Folderele de lucru conțin fișiere străine. Le păstrez.')
    for name in sorted(expected):
        src, dest = hold/name, INPUT/name
        if src.exists():
            if digest(src) != hashes[name]:
                raise RuntimeError('Fișier EN modificat în folderul de rezervă: ' + name)
            if not dest.exists():
                shutil.copyfile(src, dest)
        if not dest.exists() or digest(dest) != hashes[name]:
            raise RuntimeError('Nu pot readuce fișierul EN în fisiere_html: ' + name)
    state.pop('generated_hashes', None)
    state.update(phase='en', files=sorted(expected), design_done=False, design_started=False,
                 cleanup=False, published=[])
    save(state)
    for name in expected:
        (hold/name).unlink(missing_ok=True)
    try:
        hold.rmdir()
    except OSError:
        pass
    log('RO este publicat; proiectez și public acum EN.')

def validate_outputs(state):
    expected = set(state['files'])
    actual = html_files(OUTPUT)
    if set(actual) != expected:
        raise RuntimeError('Design incomplet sau fișiere străine în fisiere_gata. Lipsesc: ' + ', '.join(sorted(expected-set(actual))) + '; în plus: ' + ', '.join(sorted(set(actual)-expected)))
    for name, path in actual.items():
        raw = path.read_text(encoding='utf-8-sig')
        # Unele scripturi vechi adauga .html peste un URL deja terminat in .html.
        # Corectam extensiile repetate inaintea validarii canonicalului si publicarii.
        repaired = re.sub(r'(?i)\.html(?:\.html)+(?=$|[^\w.-])', '.html', raw)
        if repaired != raw:
            path.write_text(repaired, encoding='utf-8')
            log('Corectat automat .html.html in rezultatul designului: ' + name)
        source = BeautifulSoup(repaired, 'html.parser')
        if not source.html or not source.body or not source.title or not source.get_text(strip=True):
            raise RuntimeError('HTML rezultat incomplet: ' + name)
        canonical = source.select_one('link[rel~=canonical][href]')
        href = canonical['href'].strip() if canonical else ''
        try:
            url = urlparse(href)
            matches = url.scheme in ('http', 'https') and flag_filename(url, state['phase']) == name
        except ValueError:
            matches = False
        if not matches:
            raise RuntimeError(f'Canonical incorect în {state["phase"]}/{name}: {href or "lipsește"}')
    return actual


def limit_english_homepage():
    staged = INPUT / 'index.html'
    original = staged.read_bytes()
    html = original.decode('utf-8')
    legacy = runpy.run_path(str(PIPE / 'TRADUCE TOT - automat.py'))
    listing_blocks = runpy.run_path(str(PIPE / legacy['P5']))['listing_blocks']
    blocks = listing_blocks(html)
    if len(blocks) <= HOMEPAGE_INDEX_LIMIT:
        return

    for block in reversed(blocks[HOMEPAGE_INDEX_LIMIT:]):
        html = html[:block['start']] + html[block['end']:]
    trimmed = html.encode('utf-8')
    source = SITE / 'en' / staged.name
    current = source.read_bytes()
    if current not in (original, trimmed):
        raise RuntimeError('Principal/en/index.html s-a schimbat după export. Publicarea a fost oprită.')
    for path in (source, staged):
        if path == source and current == trimmed:
            continue
        temporary = path.with_suffix('.html.editor-trimming')
        temporary.write_bytes(trimmed)
        temporary.replace(path)
    log(f'Index EN: {len(blocks)} articole înainte de limitare, {HOMEPAGE_INDEX_LIMIT} după.')


def finish_design(state):
    actual = validate_outputs(state)
    state['output_hashes'] = {name: digest(path) for name, path in actual.items()}
    state['design_done'] = True
    save(state)


def run_design(state):
    expected = set(state['files'])
    inputs = html_files(INPUT)
    outputs = html_files(OUTPUT)
    unexpected = set(inputs) - expected
    if unexpected:
        raise RuntimeError('Fișiere străine în fisiere_html: ' + ', '.join(sorted(unexpected)))
    unexpected = set(outputs) - expected
    if unexpected:
        raise RuntimeError('Fișiere străine în fisiere_gata: ' + ', '.join(sorted(unexpected)))

    generated = state.get('generated_hashes')
    input_hashes = state.get('input_hashes', {}) if state.get('design_started') else {}
    if (generated and set(outputs) == expected
            and all(digest(path) == generated.get(name) for name, path in outputs.items())
            and all(digest(path) == input_hashes.get(name) for name, path in inputs.items())):
        log(f'Design {state["phase"].upper()} deja finalizat. Folosesc fișierele din fisiere_gata.')
        finish_design(state)
        return

    if outputs and not state.get('design_started'):
        raise RuntimeError('fisiere_gata conține HTML-uri din altă lucrare. Mută-le înainte de publicare.')
    if set(inputs) != expected:
        hashes = input_hashes or (state.get('en_hashes', {}) if state['phase'] == 'en' else {})
        if set(hashes) != expected:
            raise RuntimeError('Lipsesc fișiere din fisiere_html: ' + ', '.join(sorted(expected - inputs.keys())))
        restore_verified_files(SITE / state['phase'], INPUT, hashes)
    if state['phase'] == 'en' and 'index.html' in expected:
        limit_english_homepage()
    for path in outputs.values():
        path.unlink()
    state['input_hashes'] = {name:digest(INPUT/name) for name in state['files']}
    state['design_started'] = True
    state.pop('generated_hashes', None)
    save(state)
    language = state['phase']
    bat = BASE/'Sedinta 18/ENGLEZA'/f'bebe-metoda-1-{language}-NOU.bat'
    log(f'\nDesign {language.upper()}: rulez toate scripturile din BAT…')
    env = dict(os.environ, EDITOR_AUTOMATION='1', PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
    result = subprocess.run(['cmd.exe','/d','/c',str(bat)], cwd=bat.parent, env=env, stdin=subprocess.DEVNULL)
    if result.returncode:
        raise RuntimeError(f'Design {language.upper()} a eșuat (cod {result.returncode}). Fișierele sunt păstrate.')
    actual = html_files(OUTPUT)
    if set(actual) == expected:
        state['generated_hashes'] = {name: digest(path) for name, path in actual.items()}
        save(state)
    finish_design(state)


def publish_phase(state):
    if not state['design_done']:
        run_design(state)
    phase = state['phase']
    target = NEW_SITE / phase
    if not target.is_dir():
        raise RuntimeError('Lipsește folderul destinație: ' + str(target))
    remaining = [name for name in state['files'] if name not in state['published']]
    hashes = {name: state['output_hashes'][name] for name in remaining}
    restore_verified_files(target, OUTPUT, hashes)
    if remaining:
        ftp = connect()
        try:
            remote_directory(ftp, phase)
            for name in remaining:
                path = OUTPUT / name
                if digest(path) != hashes[name]:
                    raise RuntimeError('Fișierul rezultat a fost modificat: ' + name)
                log(f'Public {phase.upper()}: {name}')
                local = target / name
                if not local.is_file() or digest(local) != hashes[name]:
                    tmp = target / (name + '.editor-publishing')
                    shutil.copyfile(path, tmp)
                    if digest(tmp) != hashes[name]:
                        raise RuntimeError('Copiere locală incompletă: ' + name)
                    tmp.replace(local)
                upload_verified(ftp, path)
                state['published'].append(name)
                save(state)
        finally:
            ftp.close()
    state['cleanup'] = True
    save(state)


def cleanup(state):
    # Delete only the exact files whose successful publication was recorded.
    if set(state['published']) != set(state['files']):
        raise RuntimeError('Refuz curățarea: publicarea nu este completă.')
    for folder, key in [(INPUT,'input_hashes'), (OUTPUT,'output_hashes')]:
        for name in state['files']:
            path = folder/name
            if path.exists() and digest(path) != state[key][name]:
                raise RuntimeError('Fișier modificat după procesare; îl păstrez: ' + str(path))
    for folder in [INPUT,OUTPUT]:
        for name in state['files']:
            path = folder/name
            if path.exists():
                path.unlink()

def publish(state):
    if state['phase']=='prepare':
        state=initialize(state)
    while not state.get('complete'):
        if state.get('phase') == 'hold-en':
            hold_en(state)
        if state.get('phase') == 'restore-en':
            restore_en(state)
        if state.get('phase') == 'stage-ro':
            expected = set(state['ro_files'])
            if set(html_files(INPUT))-expected or html_files(OUTPUT):
                raise RuntimeError('Folderele de lucru conțin fișiere străine. Le păstrez.')
            for name in expected:
                src = SITE/'ro'/name
                dest = INPUT/name
                if dest.exists() and digest(src)!=digest(dest):
                    raise RuntimeError('Fișier RO diferit în folderul de lucru: ' + name)
                shutil.copyfile(src,dest)
            state.pop('generated_hashes', None)
            state.update(phase='ro',files=sorted(expected),design_done=False,design_started=False,cleanup=False,published=[])
            save(state)
        if not state.get('cleanup'):
            publish_phase(state)
        cleanup(state)
        if state.get('order') == 'ro-first':
            if state['phase'] == 'ro':
                state.update(phase='restore-en', cleanup=False)
            else:
                state['complete'] = True
        elif state['phase']=='en':
            state.update(phase='stage-ro',cleanup=False)
        else:
            state['complete']=True
        save(state)
    log('GATA: designul nou și publicarea RO + EN s-au încheiat. Copiile locale și FTP au fost verificate; fișierele procesate din folderele de lucru au fost șterse.')

def main():
    OUTPUT.mkdir(parents=True,exist_ok=True)
    INPUT.mkdir(parents=True,exist_ok=True)
    with publication_lock():
        requested = []
        if REQUEST.exists():
            try:
                request = json.loads(REQUEST.read_text(encoding='utf-8'))
                if isinstance(request, dict):
                    requested = request.get('files', [])
            except (OSError, json.JSONDecodeError) as exc:
                raise RuntimeError('Lista confirmata pentru traducere nu poate fi citita: ' + str(exc))
            if (not isinstance(requested, list) or not requested
                    or any(not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9._-]+\.html?', name, re.I) for name in requested)):
                raise RuntimeError('Lista confirmata pentru traducere este invalida. Apasa din nou Translate.')
            requested = list(dict.fromkeys(requested))
        state = json.loads(PENDING.read_text(encoding='utf-8')) if PENDING.exists() else None
        if state and not state.get('complete'):
            if requested and set(requested) != set(state['articles']):
                raise RuntimeError('Există o rulare neterminată pentru altă listă de articole.')
            if state['phase'] == 'translate':
                run = Path(state['run'])
                if run.parent != PIPE / '_traducere_claude' or not re.fullmatch(r'run_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}', run.name):
                    raise RuntimeError('Nu pot identifica folderul rulării întrerupte.')
                status = json.loads((run / 'stare.json').read_text(encoding='utf-8'))
                if status['fisiere'] != state['articles']:
                    raise RuntimeError('Lista salvată în rularea întreruptă nu corespunde.')
                log(f'Reiau rularea {run.name} de la ultimul pas salvat.')
                run_translation(['--reia', run.name])
                state = load_prepared_export()
            else:
                log('Reiau publicarea neterminată, fără o nouă traducere.')
            publish(state)
            REQUEST.unlink(missing_ok=True)
            return
        require_empty_work_folders()
        for name in requested:
            if not (SITE/'ro'/name).is_file():
                raise RuntimeError('Fisierul confirmat nu mai exista in Principal/ro: ' + name)
        ftp=connect()
        try:
            for language in ('en','ro'): remote_directory(ftp,language)
        finally: ftp.close()
        require_empty_work_folders()
        if requested:
            log('Traduc doar lista confirmata: ' + ', '.join(requested))
        run_translation(['--fisiere', *requested] if requested else [])
        publish(load_prepared_export())
        REQUEST.unlink(missing_ok=True)


def run_translation(arguments):
    env = dict(os.environ, TRADUCE_TOT_MARCAJ='', PYTHONIOENCODING='utf-8')
    # Pipe with immediate EOF avoids passing NUL stdin to nested Windows cmd/batch tasks.
    command = [sys.executable, '-u', str(Path(__file__).resolve()), '--editor-pipeline', *arguments]
    if subprocess.run(command, cwd=PIPE, env=env, input=b'').returncode:
        raise RuntimeError('Rularea traducerii s-a oprit. Publicarea va continua după terminarea pașilor rămași.')


def load_prepared_export():
    state = json.loads(PENDING.read_text(encoding='utf-8')) if PENDING.exists() else {}
    if state.get('phase') != 'prepare' or state.get('complete'):
        raise RuntimeError('Nu există un export EN verificat pentru publicare.')
    return state


if __name__=='__main__':
    if sys.argv[1:] == ['--cleanup-work-files']:
        try:
            removed = cleanup_confirmed_html(json.load(sys.stdin))
            print(json.dumps({'ok': True, 'removed': removed}, ensure_ascii=False))
        except (OSError, RuntimeError, ValueError) as error:
            print(json.dumps({'ok': False, 'error': str(error)}, ensure_ascii=False))
            sys.exit(1)
        sys.exit(0)

    if sys.argv[1:2] == ['--editor-pipeline']:
        run_editor_pipeline(sys.argv[2:])
        sys.exit(0)

    code=0
    try: main()
    except Exception as exc:
        log('EROARE: '+str(exc)); code=1
        log('Publicarea s-a oprit. Fișierele nepublicate sunt păstrate. După remediere, apasă Translate pentru reluare.')
    print(f'[[SFARSIT cod={code}]]',flush=True)
    sys.exit(code)
