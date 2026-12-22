# 윤현몰 제품 원판 이미지 → mall-img/<상품번호>.js
# mall-catalog.js의 img(목록 이미지 = 원판 전체 사진, 2:1)를 받아 작게 줄여 data URL로 저장.
# 목록 이미지가 작으면(6mm 제품은 150×75) 상품 상세 페이지의 상세 이미지(대부분 1150×576)를 대신 씀.
# 그래도 작으면(6mm 제품 상세 이미지는 640~660px) 상품 설명 이미지(data/editor/goods/…)에서 더 큰 원판 사진을 찾음:
#   원판 비율(1.6~2.4) 이미지 통째, 또는 긴 설명 이미지 맨 위의 원판 사진 덩어리(흰 바탕을 잘라냄, 사이에 흰 틈이 있는 여러 장 그림은 안 씀)
# 앱은 이 파일을 <script>로 읽어서 원판 배치·도면화 2쪽에 무늬로 채움.
#   - 쇼핑몰 이미지 서버가 다른 사이트에서 쓰는 걸 허용하지 않아(CORS 없음) 바로 연결하면 도면화(PDF)가 막힘
#   - .js(data URL)로 두면 GitHub Pages·PC에서 바로 연 파일(file://) 모두에서 됨
# GitHub Actions(.github/workflows/mall-catalog.yml)가 제품 목록 갱신 뒤에 실행. 직접 실행: python tools/update_mall_images.py
# 필요: Pillow (pip install pillow)
import base64
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

from PIL import Image, ImageChops, ImageStat

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
CATALOG = os.path.join(ROOT, 'mall-catalog.js')
OUT = os.path.join(ROOT, 'mall-img')
MANIFEST = os.path.join(OUT, 'manifest.json')  # {상품번호: 원본 주소|SPEC} — 같으면 다시 받지 않음 (SPEC가 바뀌면 전부 다시)
MAX_W = 1150     # 긴 쪽 픽셀. 쇼핑몰 원판 사진 원본이 1150×576이라 줄이지 않음 (파일 하나 ≈ 60KB)
QUALITY = 86
SPEC = 'w%d-q%d' % (MAX_W, QUALITY)
MIN_W = 600      # 목록 이미지 폭이 이보다 작으면 상품 상세 페이지의 큰 이미지를 찾아 씀
SMALL_FILE = 20000  # 이보다 작은 저장 파일 = 예전에 작은 목록 이미지로 받은 것 → 상세 이미지로 한 번 다시 시도
GOOD_W = 1000    # 이 폭보다 작으면 상품 설명 이미지에서 더 큰 원판 사진을 찾아봄 (manifest 끝 |e = 찾아봤음, 다시 안 봄)
SITE = 'https://www.younhyunmall.com'
UA = 'Mozilla/5.0 (simplecad image updater; +https://github.com/js80jjang/simplecad)'


def load_catalog():
    txt = open(CATALOG, encoding='utf-8').read()
    m = re.search(r'window\._MALL_CATALOG=(\{.*\});', txt, re.S)
    return json.loads(m.group(1))['items']


def fetch(url):
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=40) as r:
        return r.read()


def detail_image(html):
    # 상품 상세 페이지의 상세 이미지(대부분 1150×576 원판 사진) 주소 — 목록 이미지가 작을 때(6mm 제품은 150×75) 대신 씀
    m = re.search(r'https://[^"\'\s]*/goods/\d+/image/detail/[^/"\'\s]+\.(?:jpe?g|png)', html)
    return m.group(0) if m else None


def top_slab(im):
    # 긴 설명 이미지 맨 위의 첫 그림 덩어리(흰 바탕이 아닌 줄들) 상자. 사이에 흰 세로 틈(여러 장 나란히)이 있으면 None
    g = im.convert('L')
    w, h = g.size
    px = g.load()
    lim = min(h, int(w * 1.2))
    top = bot = -1
    for y in range(0, lim, 2):
        row = [px[x, y] for x in range(0, w, 4)]
        on = sum(1 for v in row if v < 245) / len(row) > 0.6
        if on and top < 0:
            top = y
        elif not on and top >= 0:
            bot = y
            break
    if top < 0 or bot < 0:
        return None
    my = (top + bot) // 2
    l, r = 0, w - 1
    while l < w and px[l, my] >= 245:
        l += 1
    while r > l and px[r, my] >= 245:
        r -= 1
    ys = range(top + 2, bot - 2, 4)
    for x in range(l + 3, r - 3):
        if all(px[x, y] >= 245 for y in ys):
            return None  # 흰 세로 틈 = 여러 장 그림
    return (l, top, r + 1, bot)


def looks_same(a, b):
    # 두 그림이 같은 원판 사진인지: 48×24로 줄여 색 차이 평균 (같은 원판 ≈ 0~9, 매장·생활 사진 ≈ 80)
    a = a.convert('RGB').resize((48, 24), Image.BILINEAR)
    b = b.convert('RGB').resize((48, 24), Image.BILINEAR)
    return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3 < 20


def editor_slab(html, cur_w, ref):
    # 상품 설명 이미지에서 cur_w보다 넓은 원판 사진(JPEG 바이트) — 없으면 None. ref = 지금 쓰는 작은 원판 사진(같은 그림일 때만 바꿈)
    urls = []
    for u in re.findall(r'(?:src|href)\s*=\s*\\?["\']([^"\'\\]*editor/goods/[^"\'\\]+?\.(?:jpe?g|png))', html, re.I):
        if 'common/' in u or re.search(r'spec\d', u, re.I):
            continue  # 공통 안내·사양 그림
        if u.startswith('//'):
            u = 'https:' + u
        elif u.startswith('/'):
            u = SITE + u
        if u not in urls:
            urls.append(u)
    for u in urls[:4]:
        try:
            im = Image.open(io.BytesIO(fetch(urllib.parse.quote(u, safe=':/%?=&')))).convert('RGB')
        except Exception as e:
            print('설명 이미지 실패', u, e, file=sys.stderr)
            continue
        w, h = im.size
        if 1.6 <= w / h <= 2.4:
            cand = im
        elif h > w * 1.5:
            box = top_slab(im)
            cand = im.crop(box) if box else None
        else:
            cand = None
        if cand and 1.6 <= cand.size[0] / cand.size[1] <= 2.4 and cand.size[0] >= cur_w * 1.3 and looks_same(cand, ref):
            buf = io.BytesIO()
            cand.save(buf, 'JPEG', quality=95)
            return buf.getvalue()
    return None


def pick_image(it):
    # 목록 이미지 → 작으면(폭 MIN_W 미만) 상세 이미지가 더 크고 원판 비율(약 2:1)일 때 그것으로
    # → 그래도 GOOD_W보다 작으면 상품 설명 이미지의 원판 사진. (그림, manifest 표시 ''|'|d'|'|d|e')
    data = fetch(it['img'])
    w = Image.open(io.BytesIO(data)).size[0]
    if w >= MIN_W or not it.get('url'):
        return data, ''
    try:
        html = fetch(it['url']).decode('utf-8', 'replace')
    except Exception as e:
        print('상품 페이지 실패', it['id'], e, file=sys.stderr)
        return data, '|d'
    try:
        src = detail_image(html)
        if src:
            d = fetch(src)
            dw, dh = Image.open(io.BytesIO(d)).size
            if dw > w and 1.6 <= dw / dh <= 2.4:
                data, w = d, dw
    except Exception as e:
        print('상세 이미지 실패', it['id'], e, file=sys.stderr)
    if w < GOOD_W:
        try:
            e_data = editor_slab(html, w, Image.open(io.BytesIO(data)))
            if e_data:
                data = e_data
        except Exception as e:
            print('설명 원판 사진 실패', it['id'], e, file=sys.stderr)
    return data, '|d|e'


def saved_width(path):
    try:
        txt = open(path, encoding='utf-8').read()
        b = base64.b64decode(re.search(r'base64,([^"\']+)', txt).group(1))
        return Image.open(io.BytesIO(b)).size[0]
    except Exception:
        return 0


def shrink(data):
    im = Image.open(io.BytesIO(data)).convert('RGB')
    im.thumbnail((MAX_W, MAX_W), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, 'JPEG', quality=QUALITY, optimize=True, progressive=True)
    return buf.getvalue()


def main():
    os.makedirs(OUT, exist_ok=True)
    items = [it for it in load_catalog() if it.get('img') and it.get('id')]
    manifest = json.load(open(MANIFEST, encoding='utf-8')) if os.path.exists(MANIFEST) else {}
    keep, done, fail = set(), 0, 0
    for it in items:
        gid, src = str(it['id']), it['img']
        path = os.path.join(OUT, gid + '.js')
        keep.add(gid)
        # 이미 받았으면 건너뜀. 단 예전에 작은 목록 이미지로 받은 것(파일 작음, 상세 확인 표시 없음)은 한 번 다시,
        # 상세 이미지까지만 확인한 것(|d)이 GOOD_W보다 작으면 설명 이미지를 한 번 더 찾아봄
        old = manifest.get(gid)
        base = src + '|' + SPEC
        if os.path.exists(path) and (old == base + '|d|e' or
                                     (old == base + '|d' and saved_width(path) >= GOOD_W) or
                                     (old == base and os.path.getsize(path) > SMALL_FILE)):
            continue
        try:
            data, mark = pick_image(it)
            b64 = base64.b64encode(shrink(data)).decode('ascii')
        except Exception as e:  # 하나 실패해도 나머지는 계속
            print('실패', gid, e, file=sys.stderr)
            fail += 1
            continue
        with open(path, 'w', encoding='utf-8', newline='\n') as f:
            f.write('// 자동 생성 — tools/update_mall_images.py\n'
                    'window._MALL_IMG=window._MALL_IMG||{};window._MALL_IMG["%s"]="data:image/jpeg;base64,%s";\n' % (gid, b64))
        manifest[gid] = src + '|' + SPEC + mark
        done += 1
        time.sleep(0.3)  # 쇼핑몰에 부담 주지 않게
    # 목록에서 빠진 제품 이미지는 지움
    for fn in os.listdir(OUT):
        gid = fn[:-3] if fn.endswith('.js') else None
        if gid and gid not in keep:
            os.remove(os.path.join(OUT, fn))
            manifest.pop(gid, None)
    manifest = {k: manifest[k] for k in sorted(manifest) if k in keep}
    with open(MANIFEST, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(manifest, f, ensure_ascii=False, indent=0)
    print('이미지 새로 받음 %d개, 실패 %d개, 전체 %d개' % (done, fail, len(manifest)))


if __name__ == '__main__':
    main()
