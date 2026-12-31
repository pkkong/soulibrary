import hashlib
import html
import json
import os
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

try:
    from PIL import Image
except Exception:
    Image = None


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLOG_DIR = os.path.join(ROOT_DIR, "content", "blog")
# Featured photos (people, premiere, place or object photos for a post's card and top) are opt-in: a post names one in
# frontmatter `photo:` and it is shown only when this registry has a complete, checked entry for it.
FEATURED_PHOTOS_JSON = os.path.join(ROOT_DIR, "public", "static", "img", "blog", "photos", "featured", "photos.json")
FEATURED_PHOTO_FIELDS = (
    "file", "file_small", "alt", "credit", "source_name", "source_url", "license", "license_url", "changes", "focus",
)
# Real rankings (a published chart or reader vote, in its own order) are opt-in too: a post names one in
# frontmatter `ranking:` and the board is shown only for a complete entry. Never rank books that the
# source did not rank, and keep each chart or period as its own board.
BLOG_RANKINGS_JSON = os.path.join(BLOG_DIR, "_rankings.json")
BLOG_RANKING_FIELDS = ("name", "source_name", "basis", "announced", "source_url", "source_label", "checked")
# Short, sourced front matter lines that put each post type's own information first (2026-12-12).
BLOG_FORMAT_FIELDS = ("person", "person_role", "pick_source", "context")
BLOG_CATEGORIES = [
    {
        "slug": "guide",
        "title": "이용 안내",
        "description": "Soulib 사용법, 서울온 준비, 전자책 앱과 대출 상태를 정리합니다.",
    },
    {
        "slug": "recommendations",
        "title": "책 추천",
        "description": "신간, 베스트셀러, 주제별 추천 목록을 준비합니다.",
    },
]
# Reader-facing topics shown in the blog navigation (2026-12-08). Book posts keep
# category_slug "recommendations" (layout, cover sets and quality checks depend on it)
# and add `topic:` in front matter. Guide posts use the "guide" topic.
BLOG_TOPICS = [
    {
        "slug": "trending",
        "title": "지금 화제",
        "description": "그날의 뉴스와 화제작에서 이어 읽을 책",
        "meta_title": "지금 화제인 이슈와 이어 읽을 책",
    },
    {
        "slug": "awards",
        "title": "수상작·베스트셀러",
        "description": "문학상 수상작, 올해의 책, 베스트셀러",
        "meta_title": "문학상 수상작·베스트셀러 전자책 모음",
    },
    {
        "slug": "celebrity",
        "title": "셀럽 추천",
        "description": "유명인이 직접 추천하거나 읽은 책",
        "meta_title": "연예인·유명인 추천 책 모음",
    },
    {
        "slug": "themes",
        "title": "테마 추천",
        "description": "방학 권장도서, 계절, 출퇴근처럼 상황별로 고른 책",
        "meta_title": "방학 권장도서·상황별 추천 전자책",
    },
    {
        "slug": "guide",
        "title": "이용 안내",
        "description": "Soulib 사용법, 서울온 준비, 전자책 앱과 대출 상태",
        "meta_title": "전자도서관 이용 안내",
    },
]
BLOG_TOPIC_SLUGS = {item["slug"] for item in BLOG_TOPICS}
DEFAULT_BOOK_TOPIC = "trending"
BLOG_SEARCH_CARD_COVERS = {
    "13.67": "/static/img/blog/book-covers/thirteen-sixtyseven.jpg",
    "긴긴밤": "/static/img/blog/book-covers/long-night.jpg",
    "그리고 아무도 없었다": "/static/img/blog/book-covers/and-then-none.jpg",
    "달러구트 꿈 백화점": "/static/img/blog/book-covers/dollargut.jpg",
    "돈의 속성": "/static/img/blog/book-covers/money-attribute.jpg",
    "돌이킬 수 없는 약속": "/static/img/blog/book-covers/promise.jpg",
    "마당을 나온 암탉": "/static/img/blog/book-covers/hen.jpg",
    "마션": "/static/img/blog/book-covers/martian.jpg",
    "미드나잇 라이브러리": "/static/img/blog/book-covers/midnight-library.jpg",
    "부의 추월차선": "/static/img/blog/book-covers/millionaire-fastlane.jpg",
    "불편한 편의점": "/static/img/blog/book-covers/inconvenient-store.jpg",
    "살인자의 기억법": "/static/img/blog/book-covers/murderer-memory.jpg",
    "삼체 1부": "/static/img/blog/book-covers/three-body.jpg",
    "세이노의 가르침": "/static/img/blog/book-covers/sayno.jpg",
    "숨": "/static/img/blog/book-covers/exhalation.jpg",
    "십각관의 살인": "/static/img/blog/book-covers/deca-house.jpg",
    "아몬드": "/static/img/blog/book-covers/almond.jpg",
    "아주 작은 습관의 힘": "/static/img/blog/book-covers/atomic-habits.jpg",
    "아름다운 아이": "/static/img/blog/book-covers/beautiful-child.jpg",
    "밝은 밤": "/static/img/blog/book-covers/bright-night.jpg",
    "역행자": "/static/img/blog/book-covers/counterflow.jpg",
    "완득이": "/static/img/blog/book-covers/wandeuk.jpg",
    "용의자 X의 헌신": "/static/img/blog/book-covers/suspect-x.jpg",
    "우리가 빛의 속도로 갈 수 없다면": "/static/img/blog/book-covers/kim-lightspeed.jpg",
    "원더": "/static/img/blog/book-covers/wonder.jpg",
    "워런 버핏 라이브": "/static/img/blog/book-covers/buffett-live.jpg",
    "워런 버핏 바이블": "/static/img/blog/book-covers/buffett-bible.jpg",
    "워런 버핏과의 점심식사, 가치투자자로 거듭나다": "/static/img/blog/book-covers/buffett-lunch.jpg",
    "워런 버핏의 주주 서한": "/static/img/blog/book-covers/buffett-letters.jpg",
    "원씽": "/static/img/blog/book-covers/one-thing.jpg",
    "천 개의 파랑": "/static/img/blog/book-covers/blue-thousand.jpg",
    "클라라와 태양": "/static/img/blog/book-covers/klara-sun.jpg",
    "트렌드 코리아 2026": "/static/img/blog/book-covers/trend-korea-2026.jpg",
    "페인트": "/static/img/blog/book-covers/paint.jpg",
    "현명한 투자자": "/static/img/blog/book-covers/intelligent-investor.jpg",
    "죽은 왕녀를 위한 파반느": "/static/img/blog/book-covers/pavane-dead-princess.jpg",
    "삼미 슈퍼스타즈의 마지막 팬클럽": "/static/img/blog/book-covers/sammi-superstars.jpg",
    "카스테라": "/static/img/blog/book-covers/castella.jpg",
    "단종애사": "/static/img/blog/book-covers/danjong-aesa.jpg",
    "박시백의 조선왕조실록 5": "/static/img/blog/book-covers/joseon-sillok-park-5.jpg",
    "금리의 역습": "/static/img/blog/book-covers/price-of-time.jpg",
    "빚으로 지은 집": "/static/img/blog/book-covers/house-of-debt.jpg",
    "돈의 심리학": "/static/img/blog/book-covers/psychology-of-money.jpg",
    "경제학 콘서트": "/static/img/blog/book-covers/undercover-economist.jpg",
    "작별들 순간들": "/static/img/blog/book-covers/farewells-moments.jpg",
    "알려지지 않은 밤과 하루": "/static/img/blog/book-covers/untold-night-and-day.jpg",
    "뱀과 물": "/static/img/blog/book-covers/snake-and-water.jpg",
    "올빼미의 없음": "/static/img/blog/book-covers/owl-absence.jpg",
    "불안의 서": "/static/img/blog/book-covers/book-of-disquiet.jpg",
    "설국": "/static/img/blog/book-covers/snow-country.jpg",
    "작별하지 않는다": "/static/img/blog/book-covers/we-do-not-part.jpg",
    "이처럼 사소한 것들": "/static/img/blog/book-covers/small-things-like-these.jpg",
    "크리스마스 캐럴": "/static/img/blog/book-covers/christmas-carol.jpg",
    "스밀라의 눈에 대한 감각": "/static/img/blog/book-covers/smilla-sense-of-snow.jpg",
    "안녕이라 그랬어": "/static/img/blog/book-covers/kim-aeran-goodbye-said.jpg",
    "바깥은 여름": "/static/img/blog/book-covers/outside-is-summer.jpg",
    "이중 하나는 거짓말": "/static/img/blog/book-covers/one-of-these-is-a-lie.jpg",
    "두근두근 내 인생": "/static/img/blog/book-covers/my-palpitating-life.jpg",
    "비행운": "/static/img/blog/book-covers/contrail-kim-aeran.jpg",
    "잊기 좋은 이름": "/static/img/blog/book-covers/name-easy-to-forget.jpg",
    "리프트오프": "/static/img/blog/book-covers/liftoff.jpg",
    "변두리 로켓": "/static/img/blog/book-covers/downtown-rocket.jpg",
    "퍼스트맨": "/static/img/blog/book-covers/first-man.jpg",
    "천문학자는 별을 보지 않는다": "/static/img/blog/book-covers/astronomer-no-stars.jpg",
    "오뒷세이아": "/static/img/blog/book-covers/odyssey-eulyoo.jpg",
    "도스토옙스키 번역 일기": "/static/img/blog/book-covers/dostoevsky-translation-diary.jpg",
    "세상이 그대를 속일지라도": "/static/img/blog/book-covers/world-deceives-you-kim-sangwook.jpg",
    "떨림과 울림": "/static/img/blog/book-covers/tremble-and-resonance.jpg",
    "나나 올리브에게": "/static/img/blog/book-covers/to-nana-olive.jpg",
    "왕이 되려던 사나이": "/static/img/blog/book-covers/man-who-would-be-king.jpg",
    "독수리는 날개치며 내렸다": "/static/img/blog/book-covers/eagle-has-landed.jpg",
    "사람의 아이들": "/static/img/blog/book-covers/children-of-men.jpg",
    "인터스텔라의 과학": "/static/img/blog/book-covers/science-of-interstellar.jpg",
    "데미안": "/static/img/blog/book-covers/demian-hesse.jpg",
    "호밀밭의 파수꾼": "/static/img/blog/book-covers/catcher-in-the-rye.jpg",
    "공부란 무엇인가": "/static/img/blog/book-covers/what-is-studying-kim-youngmin.jpg",
    "열두 발자국": "/static/img/blog/book-covers/twelve-footsteps.jpg",
    "어떻게 살 것인가": "/static/img/blog/book-covers/how-to-live-yu-simin.jpg",
    "위험한 과학책": "/static/img/blog/book-covers/what-if-munroe.jpg",
    "별의 계승자": "/static/img/blog/book-covers/inherit-the-stars.jpg",
    "달의 궁전": "/static/img/blog/book-covers/moon-palace-auster.jpg",
    "대중의 미망과 광기": "/static/img/blog/book-covers/mackay-popular-delusions.jpg",
    "금융투기의 역사": "/static/img/blog/book-covers/devil-take-the-hindmost.jpg",
    "버블: 부의 대전환": "/static/img/blog/book-covers/boom-and-bust-bubble.jpg",
    "달러는 왜 비트코인을 싫어하는가": "/static/img/blog/book-covers/bitcoin-standard-ko.jpg",
    "궤도": "/static/img/blog/book-covers/orbital-harvey.jpg",
    "예언자의 노래": "/static/img/blog/book-covers/prophet-song-lynch.jpg",
    "셔기 베인": "/static/img/blog/book-covers/shuggie-bain.jpg",
    "예감은 틀리지 않는다": "/static/img/blog/book-covers/sense-of-an-ending.jpg",
    "파이 이야기": "/static/img/blog/book-covers/life-of-pi.jpg",
    "소년과 두더지와 여우와 말": "/static/img/blog/book-covers/boy-mole-fox-horse.jpg",
    "곰돌이 푸, 행복한 일은 매일 있어": "/static/img/blog/book-covers/pooh-happy-every-day.jpg",
    "무민 가족과 보이지 않는 손님": "/static/img/blog/book-covers/moomin-invisible-guest.jpg",
    "빨강머리 앤이 하는 말": "/static/img/blog/book-covers/anne-says-baek-youngok.jpg",
    "어린 왕자": "/static/img/blog/book-covers/little-prince.jpg",
    "지위 게임": "/static/img/blog/book-covers/status-game-will-storr.jpg",
    "불안 세대": "/static/img/blog/book-covers/anxious-generation.jpg",
    "인스타 브레인": "/static/img/blog/book-covers/insta-brain.jpg",
    "피로사회": "/static/img/blog/book-covers/burnout-society-han.jpg",
    "도둑맞은 집중력": "/static/img/blog/book-covers/stolen-focus.jpg",
    "새의 선물": "/static/img/blog/book-covers/birds-gift-eun.jpg",
    "빛의 과거": "/static/img/blog/book-covers/light-of-the-past.jpg",
    "소년을 위로해줘": "/static/img/blog/book-covers/comfort-the-boy.jpg",
    "장미의 이름은 장미": "/static/img/blog/book-covers/rose-is-rose-eun.jpg",
    "또 못 버린 물건들": "/static/img/blog/book-covers/things-not-thrown-away.jpg",
    "내일 또 내일 또 내일": "/static/img/blog/book-covers/tomorrow-and-tomorrow-zevin.jpg",
    "이와타씨에게 묻다": "/static/img/blog/book-covers/ask-iwata.jpg",
    "게임 기획자의 일": "/static/img/blog/book-covers/game-planner-work.jpg",
    "닌텐도 이야기": "/static/img/blog/book-covers/nintendo-story-kim.jpg",
    "헝거 게임": "/static/img/blog/book-covers/hunger-games-1.jpg",
    "캣칭 파이어": "/static/img/blog/book-covers/hunger-games-catching-fire.jpg",
    "모킹제이": "/static/img/blog/book-covers/hunger-games-mockingjay.jpg",
    "파리대왕": "/static/img/blog/book-covers/lord-of-the-flies.jpg",
    "장갑": "/static/img/blog/book-covers/mitten-romanyshyn.jpg",
    "긴긴 겨울잠에 폭 빠진 동물들": "/static/img/blog/book-covers/hibernating-animals.jpg",
    "팥죽 할멈과 호랑이": "/static/img/blog/book-covers/patjuk-halmeom-tiger.jpg",
    "맛있는 자연 공부": "/static/img/blog/book-covers/delicious-nature-study.jpg",
    "엔비디아 젠슨 황, 생각하는 기계": "/static/img/blog/book-covers/thinking-machine-nvidia.jpg",
    "엔비디아 웨이": "/static/img/blog/book-covers/nvidia-way.jpg",
    "칩 워, 누가 반도체 전쟁의 최후 승자가 될 것인가": "/static/img/blog/book-covers/chip-war.jpg",
    "반도체 삼국지": "/static/img/blog/book-covers/semiconductor-three-kingdoms.jpg",
    "혁신기업의 딜레마": "/static/img/blog/book-covers/innovators-dilemma.jpg",
    "사계절 김치 레시피": "/static/img/blog/book-covers/four-seasons-kimchi-recipe.jpg",
    "우리 음식의 언어": "/static/img/blog/book-covers/language-of-korean-food.jpg",
    "식탁 위의 한국사": "/static/img/blog/book-covers/korean-history-on-the-table.jpg",
    "내가 백년식당에서 배운 것들": "/static/img/blog/book-covers/hundred-year-restaurant-lessons.jpg",
    "오늘 뭐 먹지?": "/static/img/blog/book-covers/kwon-yeoseon-what-to-eat.jpg",
    "BTS: THE REVIEW 방탄소년단을 리뷰하다": "/static/img/blog/book-covers/bts-the-review.jpg",
    "BTS 예술혁명": "/static/img/blog/book-covers/bts-art-revolution.jpg",
    "아리랑 1 (개정판)": "/static/img/blog/book-covers/arirang-jo-jungrae-1.jpg",
    "뮤지코필리아": "/static/img/blog/book-covers/musicophilia.jpg",
    "삼국사기": "/static/img/blog/book-covers/samguk-sagi.jpg",
    "삼국유사": "/static/img/blog/book-covers/samguk-yusa.jpg",
    "조선상고사": "/static/img/blog/book-covers/joseon-sanggosa.jpg",
    "안시성 1": "/static/img/blog/book-covers/ansiseong-1.jpg",
    "한국사 편지 1": "/static/img/blog/book-covers/korean-history-letters-1.jpg",
    "바람의 노래를 들어라": "/static/img/blog/book-covers/hear-the-wind-sing.jpg",
    "해변의 카프카 1": "/static/img/blog/book-covers/kafka-on-the-shore-1.jpg",
    "1Q84 1": "/static/img/blog/book-covers/1q84-vol1.jpg",
    "기사단장 죽이기 1": "/static/img/blog/book-covers/killing-commendatore-1.jpg",
    "도시와 그 불확실한 벽": "/static/img/blog/book-covers/city-uncertain-walls.jpg",
    "오만과 편견": "/static/img/blog/book-covers/pride-and-prejudice.jpg",
    "이성과 감성": "/static/img/blog/book-covers/sense-and-sensibility.jpg",
    "엠마": "/static/img/blog/book-covers/emma-austen.jpg",
    "설득": "/static/img/blog/book-covers/persuasion-austen.jpg",
    "제인 오스틴의 책장": "/static/img/blog/book-covers/jane-austens-bookshelf.jpg",
    "의자놀이": "/static/img/blog/book-covers/chair-game-gong-jiyoung.jpg",
    "전태일 평전": "/static/img/blog/book-covers/jeon-taeil-biography.jpg",
    "쇳밥일지": "/static/img/blog/book-covers/soetbap-diary.jpg",
    "벌레 이야기": "/static/img/blog/book-covers/bug-story-yi-cheongjun.jpg",
    "레베카": "/static/img/blog/book-covers/rebecca-du-maurier.jpg",
    "제인 에어": "/static/img/blog/book-covers/jane-eyre.jpg",
    "안나 카레니나": "/static/img/blog/book-covers/anna-karenina.jpg",
    "마리 앙투아네트": "/static/img/blog/book-covers/marie-antoinette-zweig.jpg",
    "야구 교과서": "/static/img/blog/book-covers/baseball-textbook-hample.jpg",
    "스마트 베이스볼": "/static/img/blog/book-covers/smart-baseball.jpg",
    "야구X수학": "/static/img/blog/book-covers/baseball-x-math.jpg",
    "인생은 순간이다": "/static/img/blog/book-covers/life-is-a-moment-kim-sunggeun.jpg",
    "흰": "/static/img/blog/book-covers/white-han-kang.jpg",
    "백석 전 시집": "/static/img/blog/book-covers/baek-seok-complete-poems.jpg",
    "눈의 여왕": "/static/img/blog/book-covers/snow-queen-andersen.jpg",
    "눈보라 체이스": "/static/img/blog/book-covers/snowstorm-chase.jpg",
    "그대가 곁에 없어 바람에 꽃이 집니다": "/static/img/blog/book-covers/kang-wonseok-first-poems.jpg",
    "너에게 해 주고 싶은 말": "/static/img/blog/book-covers/kang-wonseok-words-for-you.jpg",
    "하늘과 바람과 별과 시": "/static/img/blog/book-covers/sky-wind-star-poem.jpg",
    "정지용 시집": "/static/img/blog/book-covers/jeong-jiyong-poems.jpg",
    "호모 루덴스": "/static/img/blog/book-covers/homo-ludens.jpg",
    "누구나 게임을 한다": "/static/img/blog/book-covers/reality-is-broken.jpg",
    "1만 시간의 재발견": "/static/img/blog/book-covers/peak-ericsson.jpg",
    "최고의 팀은 무엇이 다른가": "/static/img/blog/book-covers/culture-code-coyle.jpg",
    "그릿": "/static/img/blog/book-covers/grit-duckworth.jpg",
    "새들의 사회성": "/static/img/blog/book-covers/sociality-of-birds-pyun.jpg",
    "시간의 감촉": "/static/img/blog/book-covers/touch-of-time-eun.jpg",
    "예술원에 드리는 보고": "/static/img/blog/book-covers/report-to-academy-lee-giho.jpg",
    "다른 사랑": "/static/img/blog/book-covers/another-love-choi-eunmi.jpg",
    "생쥐와 인간": "/static/img/blog/book-covers/of-mice-and-men-steinbeck.jpg",
    "리어왕": "/static/img/blog/book-covers/king-lear-shakespeare.jpg",
    "고도를 기다리며": "/static/img/blog/book-covers/waiting-for-godot-beckett.jpg",
    "민중의 적": "/static/img/blog/book-covers/enemy-of-the-people-ibsen.jpg",
    "최척전": "/static/img/blog/book-covers/choe-cheok-jeon.jpg",
    "안티고네": "/static/img/blog/book-covers/antigone-sophocles.jpg",
    "오리엔트 특급 살인": "/static/img/blog/book-covers/murder-on-the-orient-express-christie.jpg",
    "하쿠바산장 살인사건": "/static/img/blog/book-covers/hakuba-sanso-murder-higashino.jpg",
    "백은의 잭": "/static/img/blog/book-covers/hakugin-jack-higashino.jpg",
    "질풍론도": "/static/img/blog/book-covers/shippu-rondo-higashino.jpg",
    "나쁜 어린이 표": "/static/img/blog/book-covers/bad-kid-stickers-hwang.jpg",
    "가방 들어주는 아이": "/static/img/blog/book-covers/boy-who-carries-the-bag.jpg",
    "밤티 마을 큰돌이네 집": "/static/img/blog/book-covers/bamti-village-keundori.jpg",
    "내 이름은 삐삐 롱스타킹": "/static/img/blog/book-covers/pippi-longstocking-sigong.jpg",
    "샬롯의 거미줄": "/static/img/blog/book-covers/charlottes-web-white.jpg",
    "시를 잊은 그대에게": "/static/img/blog/book-covers/forgot-poetry-jeong-jaechan.jpg",
    "지구 끝의 온실": "/static/img/blog/book-covers/greenhouse-at-end-of-earth.jpg",
    "수학의 쓸모": "/static/img/blog/book-covers/aiq-math-usefulness.jpg",
    "수학이 생명의 언어라면": "/static/img/blog/book-covers/math-language-of-life.jpg",
    "넛지": "/static/img/blog/book-covers/nudge-final-edition.jpg",
    "휴가 갈 땐, 주기율표": "/static/img/blog/book-covers/vacation-periodic-table.jpg",
    "체리새우: 비밀글입니다": "/static/img/blog/book-covers/cherry-shrimp-secret-post.jpg",
    "아무도 들어오지 마시오": "/static/img/blog/book-covers/nobody-come-in-choi-nami.jpg",
    "푸른 사다리": "/static/img/blog/book-covers/blue-ladder-lee-oksu.jpg",
    "수레바퀴 아래서": "/static/img/blog/book-covers/beneath-the-wheel-hesse.jpg",
    "설이": "/static/img/blog/book-covers/seol-i-sim-yunkyung.jpg",
    "훌훌": "/static/img/blog/book-covers/hulhul-moon-kyungmin.jpg",
    "몽실 언니": "/static/img/blog/book-covers/mongsil-unni.jpg",
    "괭이부리말 아이들": "/static/img/blog/book-covers/kkaengiburimal-children.jpg",
    "너도 하늘말나리야": "/static/img/blog/book-covers/you-too-haneulmallinari.jpg",
    "책과 노니는 집": "/static/img/blog/book-covers/house-of-books-and-play.jpg",
    "시간 가게": "/static/img/blog/book-covers/time-shop-lee-nayoung.jpg",
    "미스 함무라비": "/static/img/blog/book-covers/miss-hammurabi-moon-yuseok.jpg",
    "인형의 집": "/static/img/blog/book-covers/a-dolls-house-ibsen.jpg",
    "나를 찾아줘": "/static/img/blog/book-covers/gone-girl-gillian-flynn.jpg",
    "고령화 가족": "/static/img/blog/book-covers/aging-family-cheon-myeonggwan.jpg",
    "평범한 결혼생활": "/static/img/blog/book-covers/ordinary-married-life-lim-kyungsun.jpg",
    "어번던스": "/static/img/blog/book-covers/abundance-klein-thompson.jpg",
    "더 커밍 웨이브": "/static/img/blog/book-covers/coming-wave-suleyman.jpg",
    "세포의 노래": "/static/img/blog/book-covers/song-of-the-cell-mukherjee.jpg",
    "코드 브레이커": "/static/img/blog/book-covers/code-breaker-isaacson.jpg",
    "프로젝트 헤일메리": "/static/img/blog/book-covers/project-hail-mary.jpg",
    "우리는 왜 잠을 자야 할까": "/static/img/blog/book-covers/why-we-sleep-walker.jpg",
    "배움의 발견": "/static/img/blog/book-covers/educated-westover.jpg",
    "요절": "/static/img/blog/book-covers/yojeol-cho-yonghun.jpg",
    "인생, 예술": "/static/img/blog/book-covers/life-art-yoon-hyejung.jpg",
    "쓰고 싶다 쓰고 싶지 않다": "/static/img/blog/book-covers/want-to-write-not-to-write.jpg",
    "그 여름의 끝": "/static/img/blog/book-covers/that-summers-end-lee-seongbok.jpg",
    "사피엔스": "/static/img/blog/book-covers/sapiens-harari.jpg",
    "노멀 피플": "/static/img/blog/book-covers/normal-people-rooney.jpg",
    "여자 없는 남자들": "/static/img/blog/book-covers/men-without-women-murakami.jpg",
    "랩걸": "/static/img/blog/book-covers/lab-girl-jahren.jpg",
    "H마트에서 울다": "/static/img/blog/book-covers/crying-in-h-mart-zauner.jpg",
    "우주 전쟁": "/static/img/blog/book-covers/war-of-the-worlds-wells.jpg",
    "당신 인생의 이야기": "/static/img/blog/book-covers/story-of-your-life-chiang.jpg",
    "파견자들": "/static/img/blog/book-covers/dispatchers-kim-choyeop.jpg",
    "어떤 물질의 사랑": "/static/img/blog/book-covers/some-matter-love-cheon-seonran.jpg",
    "지구에서 한아뿐": "/static/img/blog/book-covers/only-hana-on-earth-chung-serang.jpg",
    "빨강의 자서전": "/static/img/blog/book-covers/autobiography-of-red-carson.jpg",
    "레드 닥": "/static/img/blog/book-covers/red-doc-carson.jpg",
    "남편의 아름다움": "/static/img/blog/book-covers/beauty-of-the-husband-carson.jpg",
    "에로스, 달콤씁쓸한": "/static/img/blog/book-covers/eros-the-bittersweet-carson.jpg",
    "유리, 아이러니 그리고 신": "/static/img/blog/book-covers/glass-irony-and-god-carson.jpg",
    "짧은 이야기들": "/static/img/blog/book-covers/short-talks-carson.jpg",
    "나는 나를 파괴할 권리가 있다": "/static/img/blog/book-covers/right-to-destroy-myself-kim-youngha.jpg",
    "혼모노": "/static/img/blog/book-covers/honmono-seong-haena.jpg",
    "두고 온 여름": "/static/img/blog/book-covers/summer-left-behind-seong-haena.jpg",
    "복자에게": "/static/img/blog/book-covers/to-bokja-kim-keumhee.jpg",
    "누구에게나 친절한 교회 오빠 강민호": "/static/img/blog/book-covers/kang-minho-lee-kiho.jpg",
    "지구영웅전설": "/static/img/blog/book-covers/earth-hero-legend-park-minkyu.jpg",
    "지킬 박사와 하이드": "/static/img/blog/book-covers/jekyll-and-hyde-stevenson.jpg",
    "은하수를 여행하는 히치하이커를 위한 안내서 1": "/static/img/blog/book-covers/hitchhikers-guide-adams.jpg",
    "반지의 제왕 1": "/static/img/blog/book-covers/lord-of-the-rings-1-tolkien.jpg",
    "나니아 연대기": "/static/img/blog/book-covers/chronicles-of-narnia-lewis.jpg",
    "칵테일, 러브, 좀비": "/static/img/blog/book-covers/cocktail-love-zombie-cho-yeeun.jpg",
    "말뚝들": "/static/img/blog/book-covers/stakes-kim-hong.jpg",
    "절창": "/static/img/blog/book-covers/incised-wound-gu-byeongmo.jpg",
    "시선으로부터,": "/static/img/blog/book-covers/from-the-gaze-chung-serang.jpg",
    "사서함 110호의 우편물": "/static/img/blog/book-covers/po-box-110-lee-dowoo.jpg",
    "고양이 말씀은 나무 아래에서": "/static/img/blog/book-covers/cat-message-under-tree-aoyama.jpg",
    "듄: 익스포저": "/static/img/blog/book-covers/dune-exposures-brolin-fraser.jpg",
    "동물농장": "/static/img/blog/book-covers/animal-farm-orwell.jpg",
    "침묵의 봄": "/static/img/blog/book-covers/silent-spring-carson.jpg",
    "인간의 대지": "/static/img/blog/book-covers/terre-des-hommes-saint-exupery.jpg",
    "그들이 사는 세상 1": "/static/img/blog/book-covers/worlds-within-1-noh-heekyung.jpg",
    "세상에서 가장 아름다운 이별": "/static/img/blog/book-covers/most-beautiful-goodbye-noh-heekyung.jpg",
    "우리들의 블루스 1": "/static/img/blog/book-covers/our-blues-1-noh-heekyung.jpg",
    "지금 사랑하지 않는 자, 모두 유죄": "/static/img/blog/book-covers/noh-heekyung-guilty-not-loving-now.jpg",
    "겨울 가면 봄이 오듯, 사랑은 또 온다": "/static/img/blog/book-covers/noh-heekyung-love-comes-again-like-spring.jpg",
    "가재가 노래하는 곳": "/static/img/blog/book-covers/where-the-crawdads-sing-delia-owens.jpg",
    "단 한 사람": "/static/img/blog/book-covers/only-one-person-choi-jinyoung.jpg",
    "나의 완벽한 장례식": "/static/img/blog/book-covers/my-perfect-funeral-jo-hyunsun.jpg",
    "서늘한 대화": "/static/img/blog/book-covers/seoneulhan-daehwa-jeong-jaeseung.jpg",
    "정재승의 과학콘서트": "/static/img/blog/book-covers/science-concert-jeong-jaeseung.jpg",
    "물리학자는 영화에서 과학을 본다": "/static/img/blog/book-covers/physicist-movies-science-jeong-jaeseung.jpg",
    "쿨하게 사과하라": "/static/img/blog/book-covers/cool-apology-jeong-kim.jpg",
    "소년이 온다": "/static/img/blog/book-covers/human-acts-han-kang.jpg",
    "달려라 아비": "/static/img/blog/book-covers/run-dad-run-kim-aeran.jpg",
    "고래": "/static/img/blog/book-covers/whale-cheon-myeong-kwan.jpg",
    "안녕 주정뱅이": "/static/img/blog/book-covers/hello-drunkard-kwon-yeo-sun.jpg",
    "채식주의자(개정판)": "/static/img/blog/book-covers/vegetarian-han-kang.jpg",
    "디디의 우산": "/static/img/blog/book-covers/didis-umbrella-hwang-jungeun.jpg",
    "마흔에 읽는 쇼펜하우어": "/static/img/blog/book-covers/schopenhauer-at-forty-kang-yongsoo.jpg",
    "논어": "/static/img/blog/book-covers/analects-hyundae-jisung.jpg",
    "석가모니 인생수업": "/static/img/blog/book-covers/buddha-life-lessons-highest.jpg",
    "위대한 개츠비": "/static/img/blog/book-covers/great-gatsby-munhakdongne-kim-youngha.jpg",
    "네버무어 1": "/static/img/blog/book-covers/nevermoor-1-dione.jpg",
    "퍼시 잭슨과 올림포스의 신 01": "/static/img/blog/book-covers/percy-jackson-olympians-01-hansol.jpg",
    "위저드 베이커리(개정판)": "/static/img/blog/book-covers/wizard-bakery-revised-changbi.jpg",
    "메리 포핀스": "/static/img/blog/book-covers/mary-poppins-hummingbird.jpg",
    "싯다르타": "/static/img/blog/book-covers/siddhartha-hesse-munhakdongne.jpg",
    "니체의 초월자": "/static/img/blog/book-covers/nietzsche-ubermensch-heeut.jpg",
    "브람스를 좋아하세요": "/static/img/blog/book-covers/aimez-vous-brahms-sagan-bumwoo.jpg",
    "월든": "/static/img/blog/book-covers/walden-thoreau-200th-edition.jpg",
    "생각한다는 착각": "/static/img/blog/book-covers/mind-is-flat-nick-chater-whalebooks.jpg",
    "내면소통": "/static/img/blog/book-covers/inner-communication-kim-joohan.jpg",
    "이기적 유전자": "/static/img/blog/book-covers/selfish-gene-dawkins-eulyoo-40th.jpg",
    "녹나무의 파수꾼": "/static/img/blog/book-covers/camphor-keeper-higashino-somy.jpg",
    "삼체 1부(개정판)": "/static/img/blog/book-covers/three-body-1-revised-jaeum.jpg",
    "삼체 2부 암흑의 숲(개정판)": "/static/img/blog/book-covers/three-body-2-dark-forest-revised-jaeum.jpg",
    "삼체 3부 - 사신의 영생(개정판)": "/static/img/blog/book-covers/three-body-3-deaths-end-revised-jaeum.jpg",
    "삼체 0: 구상섬전": "/static/img/blog/book-covers/three-body-0-ball-lightning-dasan.jpg",
}
CATEGORY_ALIASES = {
    "이용 안내": "guide",
    "Soulib 이용 가이드": "guide",
    "가이드": "guide",
    "사용법": "guide",
    "전자도서관 이용 팁": "guide",
    "전자도서관 팁": "guide",
    "책 추천": "recommendations",
    "서비스 소식": "guide",
}


def _clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _category_for(meta):
    category = _clean(meta.get("category")) or "이용 안내"
    category_slug = re.sub(r"[^0-9A-Za-z_-]", "", _clean(meta.get("category_slug")))
    if not category_slug:
        category_slug = CATEGORY_ALIASES.get(category, "")
    if category_slug == "library":
        category_slug = "guide"
    if not category_slug:
        category_slug = "guide"
    category_title = next((item["title"] for item in BLOG_CATEGORIES if item["slug"] == category_slug), category)
    return category_slug, category_title


def _safe_image(value):
    url = _clean(value)
    if url.startswith("/static/") and _static_file_exists(url):
        return url
    if re.match(r"^https?://", url):
        return url
    return ""


def _static_file_exists(url):
    if not url.startswith("/static/"):
        return False
    path = os.path.join(ROOT_DIR, "public", url.lstrip("/").replace("/", os.sep))
    return os.path.isfile(path)


def _search_card_cover_url(title):
    url = BLOG_SEARCH_CARD_COVERS.get(title)
    if url and _static_file_exists(url):
        return url
    return ""


def _featured_photos():
    try:
        with open(FEATURED_PHOTOS_JSON, "r", encoding="utf-8") as f:
            entries = json.load(f).get("photos") or []
    except (OSError, ValueError, AttributeError):
        return {}
    photos = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        photo = {key: _clean(entry.get(key)) for key in FEATURED_PHOTO_FIELDS}
        if not all(photo.values()):
            continue
        if not (_static_file_exists(photo["file"]) and _static_file_exists(photo["file_small"])):
            continue
        if not photo["source_url"].startswith("https://") or not photo["license_url"].startswith("https://"):
            continue
        # Optional extras: `file_thumb` is the 4:5 crop for person cards (falls back to file_small),
        # `people` names who is in the photo and may be empty (a place or object photo). Width/height let the post figure keep the photo's shape.
        thumb = _clean(entry.get("file_thumb"))
        photo["file_thumb"] = thumb if thumb and _static_file_exists(thumb) else photo["file_small"]
        photo["people"] = _clean(entry.get("people"))
        width, height = _image_size(photo["file"])
        photo["width"], photo["height"] = (width, height) if width and height else (1280, 853)
        photo["is_portrait"] = photo["height"] > photo["width"]
        photos[photo["file"]] = photo
    return photos


def _featured_photo(meta):
    return _featured_photos().get(_clean(meta.get("photo"))) if _clean(meta.get("photo")) else None


def _rankings():
    try:
        with open(BLOG_RANKINGS_JSON, "r", encoding="utf-8") as f:
            entries = json.load(f).get("rankings") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    rankings = {}
    for key, entry in entries.items() if isinstance(entries, dict) else []:
        if not isinstance(entry, dict):
            continue
        board = {field: _clean(entry.get(field)) for field in BLOG_RANKING_FIELDS}
        if not all(board.values()) or not board["source_url"].startswith("https://"):
            continue
        items = []
        for item in entry.get("items") or []:
            if not isinstance(item, dict):
                continue
            try:
                rank = int(item.get("rank"))
            except (TypeError, ValueError):
                continue
            title = _clean(item.get("title"))
            if not title:
                continue
            votes = item.get("votes")
            items.append(
                {
                    "rank": rank,
                    "title": title,
                    "author": _clean(item.get("author")),
                    "votes": f"{int(votes):,}표" if isinstance(votes, int) else "",
                    "ebook": item.get("ebook") is True,
                }
            )
        ranks = [item["rank"] for item in items]
        # A board must be the source's own consecutive order from 1, with no gaps or repeats.
        if not items or ranks != list(range(1, len(items) + 1)):
            continue
        board["items"] = items
        board["announced_label"] = _display_date(board["announced"])
        board["checked_label"] = _display_date(board["checked"])
        rankings[key] = board
    return rankings


def _post_ranking(meta, books, slug):
    key = re.sub(r"[^0-9A-Za-z_-]", "", _clean(meta.get("ranking")))
    board = _rankings().get(key) if key else None
    if not board:
        return None
    anchors = {book["title"]: book["anchor"] for book in books}
    items = []
    for item in board["items"]:
        anchor = anchors.get(item["title"], "")
        items.append(
            {
                **item,
                "post_href": f"/blog/{slug}#{anchor}" if anchor else "",
                "anchor": anchor,
                "search_href": f"/search?q={quote(item['title'])}" if item["ebook"] and not anchor else "",
            }
        )
    return {**board, "key": key, "items": items}


def _parse_frontmatter(text):
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}, text
    raw_meta = text[4:end]
    body = text[end + 5 :]
    meta = {}
    for line in raw_meta.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip()] = value.strip().strip('"')
    return meta, body


SITE_PATH_RE = re.compile(r"^/(?!/)[^\s]*$")


def _inline(text):
    escaped = html.escape(text)

    def replace_link(match):
        # The whole line is already escaped; escaping again would show '&#x27;'.
        label = match.group(1)
        url = match.group(2)
        if SITE_PATH_RE.match(url):
            # A page on this site (/libraries, /blog/<slug>) opens in the same tab.
            return f'<a href="{url}"><span class="link-text">{label}</span></a>'
        if not re.match(r"^https?://", url):
            return label
        return f'<a href="{url}" target="_blank" rel="noopener"><span class="link-text">{label}</span></a>'

    rendered = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", replace_link, escaped)
    rendered = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", rendered)
    rendered = re.sub(r"__(.+?)__", r"<strong>\1</strong>", rendered)
    rendered = re.sub(r"==(.+?)==", r'<mark class="blog-highlight">\1</mark>', rendered)
    return rendered


@lru_cache(maxsize=64)
def _jpeg_size(path):
    """Width and height from a JPEG's SOF marker, so sizes work without Pillow (e.g. on Vercel)."""
    try:
        with open(path, "rb") as f:
            if f.read(2) != b"\xff\xd8":
                return None
            while True:
                byte = f.read(1)
                while byte and byte != b"\xff":
                    byte = f.read(1)
                while byte == b"\xff":
                    byte = f.read(1)
                if not byte:
                    return None
                marker = byte[0]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    continue
                length = int.from_bytes(f.read(2), "big")
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    data = f.read(5)
                    return int.from_bytes(data[3:5], "big"), int.from_bytes(data[1:3], "big")
                f.seek(length - 2, 1)
    except (OSError, ValueError):
        return None


def _image_size(url):
    if not url.startswith("/static/"):
        return None, None
    path = os.path.join(ROOT_DIR, "public", url.lstrip("/").replace("/", os.sep))
    if not os.path.isfile(path):
        return None, None
    if Path(path).suffix.lower() == ".svg":
        try:
            head = Path(path).read_text(encoding="utf-8")[:1000]
        except OSError:
            return None, None
        width_match = re.search(r'\bwidth="([0-9.]+)(?:px)?"', head)
        height_match = re.search(r'\bheight="([0-9.]+)(?:px)?"', head)
        if width_match and height_match:
            return int(float(width_match.group(1))), int(float(height_match.group(1)))
        viewbox_match = re.search(r'\bviewBox="([0-9.\s-]+)"', head)
        if viewbox_match:
            parts = [float(part) for part in viewbox_match.group(1).split()]
            if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
                return int(parts[2]), int(parts[3])
        return None, None
    if Path(path).suffix.lower() in (".jpg", ".jpeg"):
        size = _jpeg_size(path)
        if size:
            return size
    if Path(path).suffix.lower() == ".png":
        try:
            with open(path, "rb") as image_file:
                header = image_file.read(24)
            if header.startswith(b"\x89PNG\r\n\x1a\n") and len(header) >= 24:
                return int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")
        except OSError:
            return None, None
    if not Image:
        return None, None
    try:
        with Image.open(path) as img:
            return img.size
    except Exception:
        return None, None


def _render_image(line):
    match = re.fullmatch(r"!\[([^\]]*)\]\(([^)]+)\)", line)
    if not match:
        return None
    alt = _clean(match.group(1))
    url = _clean(match.group(2))
    if not (url.startswith("/static/") or re.match(r"^https?://", url)):
        return None
    if url.startswith("/static/") and not _static_file_exists(url):
        return None
    safe_alt = html.escape(alt, quote=True)
    safe_url = html.escape(url, quote=True)
    width, height = _image_size(url)
    size_attrs = f' width="{width}" height="{height}"' if width and height else ""
    figure_class = "blog-figure"
    if width and height and height / max(width, 1) >= 1.25:
        figure_class += " blog-figure-tall"
    if width and height and width / max(height, 1) >= 1.25:
        figure_class += " blog-figure-wide"
    if url.startswith("/static/img/blog/seoul-on/"):
        figure_class += " blog-figure-wide"
    caption = f"<figcaption>{html.escape(alt)}</figcaption>" if alt else ""
    return f'<figure class="{figure_class}"><img src="{safe_url}" alt="{safe_alt}" loading="lazy"{size_attrs}>{caption}</figure>'


_YOUTUBE_LINE = re.compile(r"\[\[youtube:([A-Za-z0-9_-]{11})\|([^\]]{1,120})\]\]")
_CHART_LINE = re.compile(r"\[\[chart:([^|\]]{1,80})\|([^|\]]{0,12})\|([^|\]]{3,600})\|([^|\]]{1,80})(?:\|(https?://[^|\]\s]+))?\]\]")


def _render_video(line):
    """Official trailer/clip: `[[youtube:VIDEO_ID|캡션]]`.

    Renders a play card with the video's own YouTube thumbnail (served by YouTube,
    lazy-loaded); the player (privacy-enhanced domain) loads only when the reader
    taps it, so the page stays fast and nothing is copied onto our server.
    """
    match = _YOUTUBE_LINE.fullmatch(line)
    if not match:
        return None
    video_id, caption = match.group(1), _clean(match.group(2))
    safe_caption = html.escape(caption)
    return (
        f'<figure class="blog-video"><button type="button" class="blog-video-play" '
        f'data-youtube-id="{video_id}" aria-label="영상 재생: {html.escape(caption, quote=True)}">'
        f'<img class="blog-video-thumb" src="https://i.ytimg.com/vi/{video_id}/hqdefault.jpg" alt="" loading="lazy" width="480" height="360">'
        f'<span class="blog-video-icon" aria-hidden="true"></span><span class="blog-video-label">{safe_caption}</span>'
        f'<span class="blog-video-note">누르면 YouTube 영상이 재생돼요</span></button>'
        f'<figcaption>{safe_caption} · <a href="https://www.youtube.com/watch?v={video_id}" target="_blank" rel="noopener">YouTube에서 보기</a></figcaption></figure>'
    )


def _render_chart(line):
    """Small bar chart drawn in HTML from numbers cited in the post.

    `[[chart:제목|단위|라벨=값;라벨=값|출처 이름|출처 URL]]` — values must come from the linked source.
    """
    match = _CHART_LINE.fullmatch(line)
    if not match:
        return None
    title, unit, raw_rows, source_name, source_url = (match.group(i) for i in range(1, 6))
    rows = []
    for part in raw_rows.split(";"):
        if "=" not in part:
            return None
        label, value = part.rsplit("=", 1)
        try:
            number = float(value.strip().replace(",", ""))
        except ValueError:
            return None
        rows.append((_clean(label), number, value.strip()))
    if not 2 <= len(rows) <= 12:
        return None
    top = max(abs(number) for _, number, _ in rows) or 1
    bars = "".join(
        f'<li><span class="blog-chart-label">{html.escape(label)}</span>'
        f'<span class="blog-chart-bar"><span style="width:{max(2, round(abs(number) / top * 100))}%"></span></span>'
        f'<span class="blog-chart-value">{html.escape(shown)}{html.escape(_clean(unit))}</span></li>'
        for label, number, shown in rows
    )
    source = html.escape(_clean(source_name))
    if source_url:
        source = f'<a href="{html.escape(source_url, quote=True)}" target="_blank" rel="noopener"><span class="link-text">{source}</span></a>'
    return (
        f'<figure class="blog-chart"><figcaption class="blog-chart-title">{html.escape(_clean(title))}</figcaption>'
        f'<ol>{bars}</ol><p class="blog-chart-source">출처: {source}</p></figure>'
    )


def _book_anchor(title):
    digest = hashlib.sha1(title.encode("utf-8")).hexdigest()[:8]
    return f"book-{digest}"


def _post_books(body):
    books = []
    seen = set()
    for raw_line in body.splitlines():
        match = re.fullmatch(r"\[\[soulib-search:([^\]]+)\]\]", raw_line.strip())
        if not match:
            continue
        parts = [_clean(part) for part in match.group(1).split("|")]
        if len(parts) < 2 or not parts[0] or parts[0] in seen:
            continue
        seen.add(parts[0])
        books.append(
            {
                "title": parts[0],
                "author": parts[1],
                "cover": _search_card_cover_url(parts[0]),
                "anchor": _book_anchor(parts[0]),
            }
        )
    return books


def _reading_minutes(body):
    text = re.sub(r"\[\[soulib-search:[^\]]+\]\]", "", body)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    chars = len(re.sub(r"\s+", "", text))
    return max(1, round(chars / 550))


def _render_soulib_search_card(line):
    match = re.fullmatch(r"\[\[soulib-search:([^\]]+)\]\]", line)
    if not match:
        return None
    parts = [_clean(part) for part in match.group(1).split("|")]
    if len(parts) < 3:
        return None
    title, meta, note = parts[:3]
    fallback_query = parts[3] if len(parts) >= 4 and parts[3] else ""
    search_query = title
    if not title:
        return None
    search_href = f"/search?q={quote(search_query)}&field=title"
    if meta:
        search_href += f"&refine={quote(meta)}"
    href = search_href
    try:
        from seo_books import find_seo_book

        book_page = find_seo_book(title, meta)
    except Exception:
        book_page = None
    if book_page:
        href = f"/books/{quote(book_page['slug'])}"
    safe_href = html.escape(href, quote=True)
    safe_search_href = html.escape(search_href, quote=True)
    safe_query = html.escape(search_query, quote=True)
    safe_fallback_query = html.escape(fallback_query, quote=True)
    safe_title = html.escape(title)
    safe_title_attr = html.escape(title, quote=True)
    safe_meta = html.escape(meta)
    safe_meta_attr = html.escape(meta, quote=True)
    safe_note = html.escape(note)
    cover_url = _search_card_cover_url(title)
    cover_attr = f' data-cover-url="{html.escape(cover_url, quote=True)}"' if cover_url else ""
    anchor_attr = f' id="{_book_anchor(title)}"'
    card = (
        f'<a class="blog-search-card"{anchor_attr} href="{safe_href}" data-search-href="{safe_search_href}" data-search-query="{safe_query}" '
        f'data-search-title="{safe_title_attr}" data-search-meta="{safe_meta_attr}" '
        f'data-fallback-query="{safe_fallback_query}"{cover_attr} '
        f'aria-label="Soulib에서 {safe_title} 대출 가능한 도서관 보기">'
        '<span class="blog-search-card-cover" aria-hidden="true"></span>'
        '<span class="blog-search-card-copy">'
        f'<strong>{safe_title}</strong>'
        f'<span class="blog-search-card-meta">{safe_meta}</span>'
        f'<small class="blog-search-card-note">{safe_note}</small>'
        '<span class="blog-search-card-cta">대출 가능한 도서관 보기</span>'
        '</span>'
        '</a>'
    )
    if not book_page:
        return card
    return f'<div class="blog-search-card-wrap">{card}{_blog_shelf_button(book_page, cover_url)}</div>'


_BOOKMARK_ICON = (
    '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2.1" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M6 4h12a1 1 0 0 1 1 1v15l-7-4-7 4V5a1 1 0 0 1 1-1Z"></path></svg>'
)


def _blog_shelf_button(book_page, cover_url):
    """Save button for cards that open a book page; same title, author and
    publisher as that page, so the shelf treats both as one book."""
    title = _clean(book_page.get("title"))
    snapshot = book_page.get("snapshot") or {}
    attrs = {
        "data-title": title,
        "data-author": _clean(book_page.get("author")),
        "data-publisher": _clean(book_page.get("publisher")),
        "data-image": snapshot.get("image_url") or cover_url or "",
        "data-url": f"/books/{quote(book_page['slug'])}",
    }
    attr_html = "".join(f' {name}="{html.escape(value, quote=True)}"' for name, value in attrs.items())
    label = html.escape(f"{title} 내 서재에 담기", quote=True)
    return (
        f'<button class="blog-shelf-btn" type="button" data-blog-shelf{attr_html} '
        f'aria-label="{label}" title="내 서재에 담기">{_BOOKMARK_ICON}</button>'
    )


def _render_advice_paragraph(line):
    labels = {
        "왜 이 책이 맞는지": ("읽기 좋은 이유", "fit"),
        "이런 독자는 건너뛰세요": ("맞지 않을 수 있는 경우", "skip"),
        "읽기 좋은 순간": ("읽기 좋은 순간", "fit"),
        "아쉬울 수 있는 점": ("아쉬울 수 있는 점", "skip"),
        "찾을 때 메모": ("찾을 때 메모", "fit"),
    }
    label_pattern = "|".join(re.escape(label) for label in labels)
    match = re.match(rf"^({label_pattern})\s*[:：]\s*(.+)$", line)
    if not match:
        return None
    raw_label, body = match.group(1), match.group(2).strip()
    display_label, tone = labels[raw_label]
    return (
        f'<p class="blog-advice blog-advice-{tone}">'
        f'<strong class="blog-advice-label">{html.escape(display_label)}</strong>'
        f'<span class="blog-advice-copy">{_inline(body)}</span>'
        '</p>'
    )


# A closing bracket and the particle after it stay on one line: "『요절』과", not "『요절』 / 과".
# Browsers allow a line break right after a closing bracket even with word-break: keep-all,
# so the word with its bracket and the particle go in one no-wrap span. Text only, never inside tags, and no
# invisible characters: copying and the blog search see the words as written.
_CLOSE_THEN_HANGUL = re.compile(r"([^\s<>]*[」』〉》)\]’”])([가-힣]+)")


def keep_particles(rendered):
    parts = re.split(r"(<[^>]+>)", rendered or "")
    return "".join(
        part if part.startswith("<") else _CLOSE_THEN_HANGUL.sub(r'<span class="keep-together">\1\2</span>', part)
        for part in parts
    )


def _render_heading(level, text):
    anchor = ""
    match = re.search(r"\s+\{#([0-9A-Za-z_-]+)\}$", text)
    if match:
        anchor = match.group(1)
        text = text[: match.start()].rstrip()
    attr = f' id="{html.escape(anchor, quote=True)}"' if anchor else ""
    return f"<h{level}{attr}>{_inline(text)}</h{level}>"


def _render_body(body):
    blocks = []
    list_items = []
    search_cards = []

    def flush_list():
        nonlocal list_items
        if list_items:
            items = "".join(f"<li>{item}</li>" for item in list_items)
            blocks.append(f"<ul>{items}</ul>")
            list_items = []

    def flush_search_cards():
        nonlocal search_cards
        if search_cards:
            blocks.append(f'<div class="blog-search-grid">{"".join(search_cards)}</div>')
            search_cards = []

    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            flush_list()
            flush_search_cards()
            continue
        search_card_html = _render_soulib_search_card(line)
        if search_card_html:
            flush_list()
            search_cards.append(search_card_html)
            continue
        image_html = _render_image(line) or _render_video(line) or _render_chart(line)
        if image_html:
            flush_list()
            flush_search_cards()
            blocks.append(image_html)
            continue
        advice_html = _render_advice_paragraph(line)
        if advice_html:
            flush_list()
            flush_search_cards()
            blocks.append(advice_html)
            continue
        if line.startswith("### "):
            flush_list()
            flush_search_cards()
            blocks.append(_render_heading(3, line[4:]))
        elif line.startswith("## "):
            flush_list()
            flush_search_cards()
            blocks.append(_render_heading(2, line[3:]))
        elif line.startswith("- "):
            flush_search_cards()
            list_items.append(_inline(line[2:]))
        else:
            flush_list()
            flush_search_cards()
            blocks.append(f"<p>{_inline(line)}</p>")
    flush_list()
    flush_search_cards()
    return keep_particles("\n".join(_feature_book_sections(blocks)))


def _compact_label(value):
    return re.sub(r"[^0-9a-z가-힣]", "", html.unescape(re.sub(r"<[^>]+>", "", value or "")).lower())


def _feature_book_sections(blocks):
    """Lift a section's single book card up under its heading.

    When a `##` section is about one book (its heading names the book and the
    section holds exactly one card), the card is rendered right below the
    heading as a feature block, the way book pages lead with the cover.
    """
    out = []
    index = 0
    book_no = 0
    while index < len(blocks):
        block = blocks[index]
        if not block.startswith("<h2"):
            out.append(block)
            index += 1
            continue
        end = index + 1
        while end < len(blocks) and not blocks[end].startswith("<h2"):
            end += 1
        section = blocks[index + 1 : end]
        grids = [i for i, b in enumerate(section) if b.startswith('<div class="blog-search-grid">')]
        heading = _compact_label(block)
        moved = False
        if len(grids) == 1 and section[grids[0]].count('class="blog-search-card"') == 1:
            grid = section[grids[0]]
            title_match = re.search(r'data-search-title="([^"]*)"', grid)
            title = _compact_label(title_match.group(1)) if title_match else ""
            if title and heading and (title in heading or heading in title):
                book_no += 1
                feature = grid.replace(
                    '<div class="blog-search-grid">', '<div class="blog-search-grid is-feature">', 1
                ).replace(
                    '<a class="blog-search-card"',
                    f'<a class="blog-search-card is-feature" data-book-index="{book_no:02d}"',
                    1,
                )
                rest = section[: grids[0]] + section[grids[0] + 1 :]
                out.append('<section class="blog-book-section">')
                out.append(block)
                out.append(feature)
                out.extend(rest)
                out.append("</section>")
                moved = True
        if not moved:
            out.append(block)
            out.extend(section)
        index = end
    return out


def _display_date(value):
    value = _clean(value)
    if not value:
        return ""
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%Y.%m.%d")
    except ValueError:
        return value


def _topic_for(meta, category_slug):
    if category_slug != "recommendations":
        return "guide"
    topic = re.sub(r"[^0-9A-Za-z_-]", "", _clean(meta.get("topic")))
    if topic in BLOG_TOPIC_SLUGS and topic != "guide":
        return topic
    return DEFAULT_BOOK_TOPIC


def _load_post(path):
    with open(path, "r", encoding="utf-8") as f:
        meta, body = _parse_frontmatter(f.read())
    slug = os.path.splitext(os.path.basename(path))[0]
    title = _clean(meta.get("title")) or slug
    category_slug, category_title = _category_for(meta)
    topic = _topic_for(meta, category_slug)
    topic_title = next((item["title"] for item in BLOG_TOPICS if item["slug"] == topic), category_title)
    image = _safe_image(meta.get("image"))
    body_books = _post_books(body)
    return {
        "slug": slug,
        "title": title,
        "description": _clean(meta.get("description")),
        "image": image,
        "image_is_external": image.startswith("http://") or image.startswith("https://"),
        # Real width and height so the cover holds its place before it loads.
        "image_size": _image_size(image) if image else (None, None),
        "image_alt": _clean(meta.get("image_alt")) or title,
        "photo": _featured_photo(meta),
        "category": topic_title,
        "category_slug": category_slug,
        "topic": topic,
        "date": _clean(meta.get("date")),
        "date_label": _display_date(meta.get("date")),
        "html": _render_body(body),
        "books": body_books,
        "ranking": _post_ranking(meta, body_books, slug),
        **{field: _clean(meta.get(field))[:60] for field in BLOG_FORMAT_FIELDS},
        "reading_minutes": _reading_minutes(body),
    }


def get_blog_posts():
    if not os.path.isdir(BLOG_DIR):
        return []
    posts = []
    for name in os.listdir(BLOG_DIR):
        if name.startswith("_") or not name.endswith(".md"):
            continue
        try:
            posts.append(_load_post(os.path.join(BLOG_DIR, name)))
        except Exception as exc:
            print(f"[blog warning] failed to load {name}: {exc}")
    return sorted(posts, key=lambda post: (post.get("date") or "", post.get("title") or ""), reverse=True)


def get_blog_post(slug):
    slug = re.sub(r"[^0-9A-Za-z_-]", "", slug or "")
    if not slug:
        return None
    for post in get_blog_posts():
        if post["slug"] == slug:
            return post
    return None


def get_blog_categories(posts=None):
    """Navigation entries: one per reader-facing topic, with post counts."""
    posts = posts if posts is not None else get_blog_posts()
    counts = {}
    latest = {}
    for post in posts:
        slug = post.get("topic") or "guide"
        counts[slug] = counts.get(slug, 0) + 1
        if slug not in latest:
            latest[slug] = post
    return [
        {
            **topic,
            "count": counts.get(topic["slug"], 0),
            "latest": latest.get(topic["slug"]),
        }
        for topic in BLOG_TOPICS
    ]
