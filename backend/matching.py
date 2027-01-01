"""识别结果的搜索词清洗与候选相关性排序。

B 站分 P / 简介里的歌名常混入文件名后缀、括号译名或连写前缀，直接拿去搜索
会出现“音乐 App 里明明有歌，但三平台候选都是空”或跑偏到其他歌。本模块只做
纯文本处理和排序，不发起网络请求，方便单元测试与三平台复用。
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any


_FILE_EXT_RE = re.compile(
    r"\.(?:lrc|srt|txt|mp3|flac|wav|m4a|aac|ogg|ape|wma|ncm|qmc\d*|krc)(?=\s*$)",
    re.IGNORECASE,
)
_BRACKET_RE = re.compile(r"[\(\[（【][^\)\]）】]*[\)\]）】]")
_WORK_TITLE_RE = re.compile(r"《[^》]*》|〈[^〉]*〉")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_ARTIST_SPLIT_RE = re.compile(
    r"[/／、,，&＆;；|｜_×✕]+"
    r"|\s+(?:with|x)\s+"
    r"|\s*(?<![a-z0-9])(?:feat\b\.?|ft\b\.?|featuring\b)\s*",
    re.IGNORECASE,
)
_INLINE_CREDIT_RE = re.compile(r"^\s*(.+?)\s*[-—–]\s*(.+?)\s*$")
# 「渡 The Crossing」这类“中文歌名 + 拉丁副标题”：平台曲库通常只登记中文主标题。
_CJK_LATIN_SUBTITLE_RE = re.compile(
    r"^(.*?[\u3400-\u9fff\u3040-\u30ff]+)\s*(?:[-–—:：~～]\s*)?[A-Za-z][A-Za-z0-9'&.,:;\- ]*$"
)
_CJK_RE = re.compile(r"[\u3400-\u9fff\u3040-\u30ff]")
_LATIN_RE = re.compile(r"[a-z]")
_GENERIC_LATIN = {
    "file", "files", "music", "audio", "video", "song", "track", "lyrics", "lyric",
    "mp3", "lrc", "flac", "wav", "m4a", "aac", "ogg", "ape", "txt",
}
# 版本词按语义分组：比较两首歌时只惩罚“目标没要求、候选却多出来”的版本，
# 这样明确搜 Live/伴奏时仍能拿到对应版本，而搜原版时翻唱/伴奏不会排前面。
_VERSION_TAG_WORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("live", ("live", "现场", "演唱会", "音乐会", "现场版", "live版", "演唱会版", "音乐会版")),
    ("cover", ("cover", "翻唱", "翻自", "翻唱版", "cover版", "原唱")),
    ("remix", (
        "remix", "混音", "dj", "dj版", "串烧", "nightcore", "8d", "加速版", "降速版",
        "电音版", "舞曲版", "sped up", "slowed",
    )),
    ("instrumental", (
        "instrumental", "伴奏", "伴奏版", "纯音乐", "消音", "karaoke", "卡拉ok", "和声版",
    )),
    ("acoustic", (
        "acoustic", "不插电", "钢琴版", "吉他版", "钢琴", "吉他", "古筝版", "小提琴版",
        "八音盒", "器乐", "器乐版", "演奏版", "木吉他版", "交响版",
    )),
    ("female", ("女声版", "女生版", "女版")),
    ("male", ("男声版", "男生版", "男版")),
    ("ai", ("ai",)),
    ("rerecord", (
        "taylor's version", "taylors version", "重制", "重置", "重生", "重录", "再录",
        "re-recorded", "re-recording", "remaster", "remastered",
    )),
    ("version", ("version", "edition", "mix", "edit", "版", "改编", "合唱")),
)
_VERSION_WORDS = tuple(dict.fromkeys(
    word for _tag, words in _VERSION_TAG_WORDS for word in words
))
# 括号里出现这些词时是版本/角色说明（如 "(Cover 周杰伦)"、"（翻唱）"），
# 不能把括号里的名字当成歌手别名。
_ALIAS_BLOCK_WORDS = tuple(dict.fromkeys(_VERSION_WORDS + (
    "翻自", "原唱", "原版", "改编", "演奏", "合唱", "乐队", "组合",
    "词曲", "作词", "作曲", "编曲", "制作", "制作人", "监制", "出品", "演唱", "歌手",
    "主题曲", "主题歌", "片尾曲", "片头曲", "插曲", "推广曲", "宣传曲", "原声带", "配乐",
)))
# 影视/游戏 OST 说明里的强标记；出现在歌手字段说明这是一个作品描述而不是人名。
_NON_ARTIST_MARKERS = (
    "主题曲", "主题歌", "片尾曲", "片头曲", "片尾歌", "片头歌", "插曲",
    "推广曲", "宣传曲", "概念曲", "印象曲", "原声带", "原声大碟", "原声音乐",
    "主题音乐", "配乐", "ost", "bgm", "soundtrack", "theme song", "original soundtrack",
)
_OST_MARKERS = (
    "主题曲", "主题歌", "片尾曲", "片头曲", "片尾歌", "片头歌", "插曲",
    "推广曲", "宣传曲", "概念曲", "印象曲", "原声带", "原声大碟", "原声音乐",
    "主题音乐", "配乐", "ost", "bgm",
)
_WORK_TYPE_WORDS = (
    "电视剧", "电影", "动画", "动漫", "游戏", "广播剧", "网络剧", "影视剧",
    "纪录片", "综艺", "舞台剧", "音乐剧", "节目",
)
# 指纹/识别结果里常见的“没有歌手信息”占位写法；它们不是真正的歌手名，不能拿来过滤候选。
_PLACEHOLDER_ARTISTS = {
    "unknown", "unknown artist", "unknown artists", "unknown singer", "unknown artist(s)",
    "various artists", "various", "va", "v.a.", "n/a", "na", "none", "null", "artist",
    "未知", "未知歌手", "未知艺术家", "未知艺人", "佚名", "无名", "群星", "未知作者",
}

# 三平台曲库常用繁简/异体写法不同。只用于比较，不改展示给用户的原文。
# 基础表来自 Windows NLS 的 LCMAP_SIMPLIFIED_CHINESE（逐字覆盖 2473 个繁体字），
# 再补上 NLS 未覆盖或需要统一的常见字（如「後→后」「於→于」「鍾→钟」「麼→么」）。
_T2S_TRAD = (
    '\ufeff丟並亂亙亞伋伕佇佈佔佪併來侖侶侷俁係俠倀倆倉個們倖倣倫偉側偵偺偽傑傖傘備傢傭傯傳傴債傷傾僂僅僇僉僑僕僥僨僱價儀儂億儅儈儉儐儔儕儘償優儲儷儸儺儻儼兇兌兒兗內兩冊',
    '冑冪凈凍凜凱別刪剄則剋剎剛剝剮剴創剷劃劇劉劊劌劍劑劻勁動勗務勛勝勞勢勣勦勱勵勸勻匭匯匱區協卹卻厙厭厲厴參叢吋吳吶呂呎咼員唄唸問啞啟啣喚喪喫喬單喲嗆嗇嗎嗚嗩嗶嘆嘍',
    '嘔嘖嘗嘜嘩嘮嘯嘰嘵嘸噁噓噠噥噦噯噲噴噸噹嚀嚇嚌嚕嚙嚥嚦嚨嚮嚳嚴嚶囀囁囂囅囈囉囌囑囪圇國圍園圓圖團坰埡執堅堊堝堯報場堿塊塋塏塒塗塢塤塵塹墊墑墜墮墳墻墾壇壎壓壘壙壚',
    '壞壟壢壩壯壺壽夠夢夾奐奧奩奪奮妝妳姍姦姪娛婁婦婭媧媯媼媽嫗嫵嫻嬈嬋嬌嬙嬝嬡嬤嬪嬰嬸孃孌孫學孿宮寢實寧審寫寬寵寶將專尋對導尷屆屜屝屢層屨屬岡岧峴島峽崍崗崙崠崢崳嵐',
    '嵒嶁嶄嶇嶗嶠嶧嶸嶺嶼嶽巋巑巒巔巖巰巹帥師帳帶幀幃幗幘幟幣幫幬幹幾庂庫廁廂廄廈廚廝廟廠廡廢廣廩廬廱廳弒弔弳張強彆彈彊彌彎彙彥彫彿徑從徠復徬徹恆恥悅悵悶悽惡惱惲惻愛',
    '愜愨愴愷愾慄慇態慍慘慚慟慣慪慫慮慳慶慼憂憊憐憑憒憚憤憫憮憲憶懇應懌懍懞懟懣懨懲懶懷懸懺懼懾戀戇戉戔戧戩戰戲戶扐扠扢扺抃抆抎抴拋挶挾捍捨捫捲掃掄掙掛採揀揚換揮揹搆',
    '損搖搗搟搶摑摜摟摯摳摶摻撈撐撓撚撟撢撣撥撫撲撳撻撾撿擁擄擇擊擋擔據擠擣擬擯擰擱擲擴擷擺擻擼擾攄攆攏攔攖攙攛攜攝攢攣攤攪攬攷敗敘敵數斂斃斕斬斷旂時晉晝晞暈暉暘暢暫',
    '暱暸曄曆曇曉曖曠曬書會朧朮杇東枙枴柵桿梔條梟棄棖棗棟棧棲椏楊楓楨業極榦榪榮榿槃構槍槓槧槨槳樁樂樅樑樓標樞樣樸樹樺橈橋機橢橫檁檉檔檜檢檣檯檳檸檻櫃櫓櫚櫛櫝櫞櫟櫥櫧',
    '櫨櫪櫬櫳櫸櫺櫻欄權欏欒欖欞欽歎歐歟歡歲歷歸歿殘殞殤殫殮殯殲殺殼毀毆毌毬毿氈氌氣氫氬氳氾汍汎汙決沒沖況洩洶浬浹涇涼淒淚淥淨淪淵淶淺渙減渦測渾湊湞湧湯溈準溝溫溼滄滅',
    '滌滎滬滯滲滷滸滾滿漁漚漢漣漬漲漸漿潁潑潔潛潟潤潯潰潷潿澀澆澇澗澠澤澩澮澱濁濃濕濘濛濟濤濫濰濱濺濼濾瀅瀆瀉瀋瀏瀕瀘瀝瀟瀠瀧瀨瀰瀲瀾灃灄灑灕灘灝灣灤災為烏烴無煉煒煙',
    '煢煥煩煬熒熗熱熾燁燄燈燉燐燒燙燜營燦燬燭燴燼燾爍爐爛爭爺爾牆牘牪牴牽犖犛犢犧狀狹狽猙猶猻獄獅獎獨獪獫獮獰獲獵獷獸獺獻獼玀玆玨珮現琺琿瑋瑣瑤瑩瑪瑯璉璣璦環璽瓊瓏瓔',
    '瓖瓚甌甕產甦畝畢畫畬異當疇疊疿痙痠痲痳痺瘋瘍瘓瘞瘡瘧瘺療癆癇癉癘癟癡癢癤癥癩癬癭癮癰癱癲發皚皰皸皺皻盜盞盡監盤盧盪眥眾睏睜睞睪瞇瞞瞭瞼矇矓矚矯砲硃硤硨硯碩碭確碼',
    '磚磣磧磯磽礎礙礦礪礫礬礱祅祇祐祕祿禍禎禦禪禮禰禱禿秈稅稈稜稟種稱穀穌積穎穡穢穩穫窩窪窮窯窶窺竄竅竇竊競笻筆筍筧箄箇箋箏節範築篋篠篤篩篳簀簍簑簞簡簣簫簷簽簾籃籌籐',
    '籜籟籠籤籥籩籪籬籮籲粵糝糞糢糧糰糲糴糶糾紀紂約紅紆紇紈紉紋納紐紓純紕紗紙級紛紜紡細紱紲紳紹紺紼紿絀終絃組絆絎結絕絛絞絡絢給絨統絲絳絹綁綃綆綈綏經綜綞綠綢綣綬維綰',
    '綱網綴綵綸綹綺綻綽綾綿緄緇緊緋緒緗緘緙線緝緞締緡緣緦編緩緬緯緱緲練緶緹緻縈縉縊縋縐縑縚縛縝縞縟縣縫縭縮縯縱縲縳縴縵縶縷縹總績繃繅繆繈繒織繕繚繞繡繢繩繪繫繭繯繰繳',
    '繹繼繽繾纈纊續纍纏纓纔纖纘纜缽罈罌罰罵罷羅羆羈羋羥羨義習翹耑耬聖聞聯聰聲聳聵聶職聹聽聾肅脅脈脛脣脧脩脫脹腎腡腦腫腳腸膃膚膠膩膽膾膿臉臍臏臘臚臟臠臥臨臺與興舉舊艙',
    '艣艤艦艫艱艷艸芐芻苧茍茲荊莊莖莢莧華菴萇萊萬萵葉葒著葦葯葷蒔蒞蒼蓀蓋蓮蓯蓽蔆蔔蔞蔣蔥蔦蔭蕁蕆蕎蕓蕕蕘蕢蕩蕪蕭蕷薈薊薌薑薔薟薦薧薩薺藍藎藝藥藪藶藷藹藺蘄蘆蘇蘊蘋蘗',
    '蘚蘞蘢蘭蘺蘿處虛虜號虧蛺蛻蜆蝕蝦蝸螄螞螢螻蟄蟈蟣蟬蟯蟲蟶蟻蠅蠆蠐蠑蠔蠟蠣蠱蠶蠻衊術衛衝衹袞裊裏補裝裡製複褲褳褸褻襖襝襠襤襪襬襯襲覈見規覓視覘覡覦親覬覯覲覷覺覽覿',
    '觀觔觴觶觸訂訃計訊訌討訐訓訕訖託記訛訝訟訢訣訥訪設許訴訶診註証詁詆詎詐詒詔評詘詛詞詠詡詢詣試詩詫詬詭詮詰話該詳詵詼詿誄誅誆誇誌認誑誒誕誘誚語誠誡誣誤誥誦誨說誰課',
    '誶誹誼調諂諄談諉請諍諏諑諒論諗諛諜諞諢諤諦諧諫諭諮諱諳諶諷諸諺諼諾謀謁謂謄謅謊謎謐謔謖謗謙謚講謝謠謨謫謬謳謹謾證譎譏譖識譙譚譜譟譫譯議譴護譽讀變讎讒讓讕讖讚讜讞',
    '豈豎豐豔豬貍貓貝貞負財貢貧貨販貪貫責貯貰貲貳貴貶買貸貺費貼貽貿賀賁賂賃賄賅資賈賊賑賒賓賕賚賜賞賠賡賢賣賤賦賧質賬賭賴賺賻購賽賾贄贅贈贊贍贏贐贓贖贗贛趕趙趨趲跡跼',
    '踐踡踫踴蹌蹕蹠蹣蹤蹺躉躊躋躍躑躒躓躕躚躡躥躦躪軀車軋軌軍軒軔軛軟軫軸軹軺軻軼軾較輅輇載輊輒輓輔輕輛輜輝輞輟輥輦輩輪輯輳輸輻輾輿轂轄轅轆轉轍轎轔轟轡轢轤辦辭辮辯農',
    '迆迴迺逕這連週進遊運過達違遙遜遞遠適遲遷選遺遼邁還邇邊邏邐郃郟郵鄆鄉鄒鄔鄖鄧鄭鄰鄲鄴鄶鄺酈醃醜醞醫醬釀釁釃釅釋釐釓釔釕釗釘釙針釣釤釦釧釩釬釵釷釹鈀鈁鈄鈉鈍鈐鈑鈔',
    '鈕鈞鈣鈥鈦鈧鈮鈰鈳鈴鈷鈸鈹鈺鈽鈾鈿鉀鉅鉆鉈鉉鉋鉍鉑鉗鉚鉛鉞鉤鉦鉬鉭鉸鉺鉻鉿銀銃銅銑銓銖銘銚銜銠銣銥銦銨銩銪銫銬銲銳銷銹銻銼鋁鋃鋅鋇鋌鋏鋒鋝鋟鋤鋦鋨鋪鋮鋯鋰鋱鋸鋼',
    '錁錄錆錈錐錒錕錘錙錚錛錟錠錢錦錨錫錮錯錳錶錸鍆鍇鍊鍋鍍鍔鍘鍛鍤鍥鍬鍰鍵鍶鍺鍾鎂鎊鎔鎖鎗鎘鎢鎣鎦鎧鎩鎪鎬鎮鎰鎳鎵鏃鏇鏈鏌鏍鏑鏗鏘鏜鏝鏞鏟鏡鏢鏤鏨鏵鏷鏹鏽鐃鐉鐋鐐鐒',
    '鐓鐔鐘鐙鐠鐨鐫鐮鐲鐳鐵鐸鐺鐽鐿鑄鑊鑌鑑鑒鑠鑣鑤鑭鑰鑲鑷鑼鑽鑾鑿長門閂閃閆閉開閌閎閏閑閒間閔閘閡閣閤閥閨閩閫閬閭閱閶閹閻閼閽閾閿闃闆闈闊闋闌闐闔闕闖關闞闡闢闥阨阯',
    '陘陜陝陣陰陳陸陽隄隉隊階隕際隨險隱隴隸隻雋雖雙雛雜雞離難雲電霑霤霧霽靂靄靈靚靜靦靨鞏鞦韁韃韆韉韋韌韓韙韜韞韻響頁頂頃項順頇須頊頌頎頏預頑頒頓頗領頜頡頤頦頭頰頷頸',
    '頹頻顆題額顎顏顓願顙顛類顢顥顧顫顯顰顱顳顴風颮颯颱颳颶颺颼飄飆飛飢飩飪飫飭飯飲飴飼飽飾餃餅餉養餌餑餒餓餘餚餛餞餡館餳餵餼餽餾餿饃饅饈饉饋饌饑饒饗饜饞馬馭馮馱馳馴',
    '駁駐駑駒駔駕駘駙駛駝駟駢駭駱駿騁騅騍騎騏騖騙騫騭騮騰騶騷騸騾驀驁驂驃驄驅驊驍驏驕驗驚驛驟驢驤驥驪骯髏髒體髕髖髮鬆鬍鬚鬢鬥鬧鬨鬩鬮鬱魎魘魚魯魴魷鮐鮑鮒鮚鮞鮪鮫鮭鮮',
    '鯀鯁鯇鯉鯊鯔鯖鯛鯡鯢鯤鯧鯨鯪鯫鯰鯽鰈鰉鰍鰒鰓鰣鰥鰨鰩鰭鰱鰲鰳鰷鰹鰻鰾鱈鱉鱒鱔鱖鱗鱘鱟鱧鱭鱷鱸鱺鳥鳧鳩鳳鳴鳶鴆鴇鴉鴕鴛鴝鴟鴣鴦鴨鴯鴰鴻鴿鵂鵑鵒鵓鵜鵝鵠鵡鵪鵬鵯鵲鶇',
    '鶉鶘鶚鶩鶯鶱鶴鶻鶼鶿鷂鷓鷗鷙鷚鷥鷦鷯鷲鷳鷴鷸鷹鷺鸕鸚鸛鸝鸞鹵鹹鹺鹼鹽麗麥麩麵麼黃黌點黨黲黴黷黽黿鼇鼉鼕鼴齊齋齏齒齔齙齜齟齠齡齣齦齧齪齬齲齷龍龐龔龕龜',
)
_T2S_SIMP = (
    '\ufeff丢并乱亘亚汲夫伫布占徊并来仑侣局俣系侠伥俩仓个们幸仿伦伟侧侦咱伪杰伧伞备家佣偬传伛债伤倾偻仅戮佥侨仆侥偾雇价仪侬亿当侩俭傧俦侪尽偿优储俪罗傩傥俨凶兑儿兖内两册',
    '胄幂净冻凛凯别删刭则克刹刚剥剐剀创铲划剧刘刽刿剑剂匡劲动勖务勋胜劳势积剿劢励劝匀匦汇匮区协恤却厍厌厉厣参丛寸吴呐吕尺呙员呗念问哑启衔唤丧吃乔单哟呛啬吗呜唢哔叹喽',
    '呕啧尝唛哗唠啸叽哓呒恶嘘哒哝哕嗳哙喷吨当咛吓哜噜啮咽呖咙向喾严嘤啭嗫嚣冁呓罗苏嘱囱囵国围园圆图团垧垭执坚垩埚尧报场碱块茔垲埘涂坞埙尘堑垫墒坠堕坟墙垦坛埙压垒圹垆',
    '坏垄坜坝壮壶寿够梦夹奂奥奁夺奋妆你姗奸侄娱娄妇娅娲妫媪妈妪妩娴娆婵娇嫱袅嫒嬷嫔婴婶娘娈孙学孪宫寝实宁审写宽宠宝将专寻对导尴届屉扉屡层屦属冈迢岘岛峡崃岗仑岽峥嵛岚',
    '岩嵝崭岖崂峤峄嵘岭屿岳岿漓峦巅岩巯卺帅师帐带帧帏帼帻帜币帮帱干几仄库厕厢厩厦厨厮庙厂庑废广廪庐痈厅弑吊弪张强别弹强弥弯汇彦雕佛径从徕复旁彻恒耻悦怅闷凄恶恼恽恻爱',
    '惬悫怆恺忾栗殷态愠惨惭恸惯怄怂虑悭庆戚忧惫怜凭愦惮愤悯怃宪忆恳应怿檩蒙怼懑恹惩懒怀悬忏惧慑恋戆钺戋戗戬战戏户仂叉扦抵拚擦殒曳抛局挟扞舍扪卷扫抡挣挂采拣扬换挥背构',
    '损摇捣擀抢掴掼搂挚抠抟掺捞撑挠捻挢掸掸拨抚扑揿挞挝捡拥掳择击挡担据挤捣拟摈拧搁掷扩撷摆擞撸扰摅撵拢拦撄搀撺携摄攒挛摊搅揽考败叙敌数敛毙斓斩断旗时晋昼曦晕晖阳畅暂',
    '昵了晔历昙晓暧旷晒书会胧术圬东栀拐栅杆栀条枭弃枨枣栋栈栖桠杨枫桢业极干杩荣桤盘构枪杠椠椁桨桩乐枞梁楼标枢样朴树桦桡桥机椭横檩柽档桧检樯台槟柠槛柜橹榈栉椟橼栎橱槠',
    '栌枥榇栊榉棂樱栏权椤栾榄棂钦叹欧欤欢岁历归殁残殒殇殚殓殡歼杀壳毁殴毋球毵毡氇气氢氩氲泛丸泛污决没冲况泄汹里浃泾凉凄泪渌净沦渊涞浅涣减涡测浑凑浈涌汤沩准沟温湿沧灭',
    '涤荥沪滞渗卤浒滚满渔沤汉涟渍涨渐浆颍泼洁潜泻润浔溃滗涠涩浇涝涧渑泽泶浍淀浊浓湿泞蒙济涛滥潍滨溅泺滤滢渎泻渖浏濒泸沥潇潆泷濑弥潋澜沣滠洒漓滩灏湾滦灾为乌烃无炼炜烟',
    '茕焕烦炀荧炝热炽烨焰灯炖磷烧烫焖营灿毁烛烩烬焘烁炉烂争爷尔墙牍瘪抵牵荦犁犊牺状狭狈狰犹狲狱狮奖独狯猃猕狞获猎犷兽獭献猕猡兹珏佩现珐珲玮琐瑶莹玛琅琏玑瑷环玺琼珑璎',
    '镶瓒瓯瓮产苏亩毕画畲异当畴叠痱痉酸麻麻痹疯疡痪瘗疮疟瘘疗痨痫瘅疠瘪痴痒疖症癞癣瘿瘾痈瘫癫发皑疱皲皱隳盗盏尽监盘卢荡眦众困睁睐睾眯瞒了睑蒙胧瞩矫炮朱硖砗砚硕砀确码',
    '砖碜碛矶硗础碍矿砺砾矾砻祆只佑秘禄祸祯御禅礼祢祷秃籼税秆棱禀种称谷稣积颖穑秽稳获窝洼穷窑窭窥窜窍窦窃竞筇笔笋笕箅个笺筝节范筑箧筱笃筛筚箦篓蓑箪简篑箫檐签帘篮筹藤',
    '箨籁笼签龠笾簖篱箩吁粤糁粪馍粮团粝籴粜纠纪纣约红纡纥纨纫纹纳纽纾纯纰纱纸级纷纭纺细绂绁绅绍绀绋绐绌终弦组绊绗结绝绦绞络绚给绒统丝绦绢绑绡绠绨绥经综缍绿绸绻绶维绾',
    '纲网缀彩纶绺绮绽绰绫绵绲缁紧绯绪缃缄缂线缉缎缔缗缘缌编缓缅纬缑缈练缏缇致萦缙缢缒绉缣绦缚缜缟缛县缝缡缩演纵缧缚纤缦絷缕缥总绩绷缫缪襁缯织缮缭绕绣缋绳绘系茧缳缲缴',
    '绎继缤缱缬纩续累缠缨才纤缵缆钵坛罂罚骂罢罗罴羁芈羟羡义习翘端耧圣闻联聪声耸聩聂职聍听聋肃胁脉胫唇睃修脱胀肾脶脑肿脚肠腽肤胶腻胆脍脓脸脐膑腊胪脏脔卧临台与兴举旧舱',
    '橹舣舰舻艰艳艹苄刍苎苟兹荆庄茎荚苋华庵苌莱万莴叶荭着苇药荤莳莅苍荪盖莲苁荜菱卜蒌蒋葱茑荫荨蒇荞芸莸荛蒉荡芜萧蓣荟蓟芗姜蔷莶荐槁萨荠蓝荩艺药薮苈薯蔼蔺蕲芦苏蕴苹蘖',
    '藓蔹茏兰蓠萝处虚虏号亏蛱蜕蚬蚀虾蜗蛳蚂萤蝼蛰蝈虮蝉蛲虫蛏蚁蝇虿蛴蝾蚝蜡蛎蛊蚕蛮蔑术卫冲只衮袅里补装里制复裤裢褛亵袄裣裆褴袜摆衬袭核见规觅视觇觋觎亲觊觏觐觑觉览觌',
    '观筋觞觯触订讣计讯讧讨讦训讪讫托记讹讶讼欣诀讷访设许诉诃诊注证诂诋讵诈诒诏评诎诅词咏诩询诣试诗诧诟诡诠诘话该详诜诙诖诔诛诓夸志认诳诶诞诱诮语诚诫诬误诰诵诲说谁课',
    '谇诽谊调谄谆谈诿请诤诹诼谅论谂谀谍谝诨谔谛谐谏谕谘讳谙谌讽诸谚谖诺谋谒谓誊诌谎谜谧谑谡谤谦谥讲谢谣谟谪谬讴谨谩证谲讥谮识谯谭谱噪谵译议谴护誉读变雠谗让谰谶赞谠谳',
    '岂竖丰艳猪狸猫贝贞负财贡贫货贩贪贯责贮贳赀贰贵贬买贷贶费贴贻贸贺贲赂赁贿赅资贾贼赈赊宾赇赉赐赏赔赓贤卖贱赋赕质账赌赖赚赙购赛赜贽赘赠赞赡赢赆赃赎赝赣赶赵趋趱迹局',
    '践蜷碰踊跄跸跖蹒踪跷趸踌跻跃踯跞踬蹰跹蹑蹿躜躏躯车轧轨军轩轫轭软轸轴轵轺轲轶轼较辂辁载轾辄挽辅轻辆辎辉辋辍辊辇辈轮辑辏输辐辗舆毂辖辕辘转辙轿辚轰辔轹轳办辞辫辩农',
    '迤回乃迳这连周进游运过达违遥逊递远适迟迁选遗辽迈还迩边逻逦合郏邮郓乡邹邬郧邓郑邻郸邺郐邝郦腌丑酝医酱酿衅酾酽释厘钆钇钌钊钉钋针钓钐扣钏钒钎钗钍钕钯钫钭钠钝钤钣钞',
    '钮钧钙钬钛钪铌铈钶铃钴钹铍钰钸铀钿钾钜钻铊铉刨铋铂钳铆铅钺钩钲钼钽铰铒铬铪银铳铜铣铨铢铭铫衔铑铷铱铟铵铥铕铯铐焊锐销锈锑锉铝锒锌钡铤铗锋锊锓锄锔锇铺铖锆锂铽锯钢',
    '锞录锖锩锥锕锟锤锱铮锛锬锭钱锦锚锡锢错锰表铼钔锴链锅镀锷铡锻锸锲锹锾键锶锗锺镁镑熔锁枪镉钨蓥镏铠铩锼镐镇镒镍镓镞镟链镆镙镝铿锵镗镘镛铲镜镖镂錾铧镤镪锈铙铣铴镣铹',
    '镦镡钟镫镨镄镌镰镯镭铁铎铛钽镱铸镬镔监鉴铄镳刨镧钥镶镊锣钻銮凿长门闩闪闫闭开闶闳闰闲闲间闵闸阂阁合阀闺闽阃阆闾阅阊阉阎阏阍阈阌阒板闱阔阕阑阗阖阙闯关阚阐辟闼厄址',
    '陉陕陕阵阴陈陆阳堤陧队阶陨际随险隐陇隶只隽虽双雏杂鸡离难云电沾溜雾霁雳霭灵靓静腼靥巩秋缰鞑千鞯韦韧韩韪韬韫韵响页顶顷项顺顸须顼颂颀颃预顽颁顿颇领颌颉颐颏头颊颔颈',
    '颓频颗题额颚颜颛愿颡颠类颟颢顾颤显颦颅颞颧风飑飒台刮飓扬飕飘飙飞饥饨饪饫饬饭饮饴饲饱饰饺饼饷养饵饽馁饿余肴馄饯馅馆饧喂饩馈馏馊馍馒馐馑馈馔饥饶飨餍馋马驭冯驮驰驯',
    '驳驻驽驹驵驾骀驸驶驼驷骈骇骆骏骋骓骒骑骐骛骗骞骘骝腾驺骚骟骡蓦骜骖骠骢驱骅骁骣骄验惊驿骤驴骧骥骊肮髅脏体髌髋发松胡须鬓斗闹哄阋阄郁魉魇鱼鲁鲂鱿鲐鲍鲋鲒鲕鲔鲛鲑鲜',
    '鲧鲠鲩鲤鲨鲻鲭鲷鲱鲵鲲鲳鲸鲮鲰鲶鲫鲽鳇鳅鳆鳃鲥鳏鳎鳐鳍鲢鳌鳓鲦鲣鳗鳔鳕鳖鳟鳝鳜鳞鲟鲎鳢鲚鳄鲈鲡鸟凫鸠凤鸣鸢鸩鸨鸦鸵鸳鸲鸱鸪鸯鸭鸸鸹鸿鸽鸺鹃鹆鹁鹈鹅鹄鹉鹌鹏鹎鹊鸫',
    '鹑鹕鹗鹜莺骞鹤鹘鹣鹚鹞鹧鸥鸷鹨鸶鹪鹩鹫鹇鹇鹬鹰鹭鸬鹦鹳鹂鸾卤咸鹾硷盐丽麦麸面麽黄黉点党黪霉黩黾鼋鳌鼍冬鼹齐斋齑齿龀龅龇龃龆龄出龈啮龊龉龋龌龙庞龚龛龟',
)
_TRAD_TO_SIMP = str.maketrans("".join(_T2S_TRAD), "".join(_T2S_SIMP))
_TRAD_TO_SIMP.update(str.maketrans({
    "後": "后", "於": "于", "麽": "么", "鍾": "钟",
    "師": "师", "學": "学", "業": "业", "樂": "乐", "聲": "声", "雲": "云",
    "夢": "梦", "愛": "爱", "風": "风", "飛": "飞", "鳥": "鸟", "龍": "龙",
    "韓": "韩", "國": "国", "語": "语", "說": "说", "話": "话", "聽": "听",
    "見": "见", "覺": "觉", "親": "亲", "裡": "里", "裏": "里",
    "髮": "发", "發": "发", "時": "时", "間": "间", "門": "门", "問": "问",
    "開": "开", "關": "关", "長": "长", "頭": "头", "總": "总", "東": "东",
    "車": "车", "馬": "马", "魚": "鱼", "島": "岛", "灣": "湾", "緣": "缘",
    "這": "这", "麼": "么", "為": "为", "與": "与", "無": "无", "過": "过",
    "還": "还", "讓": "让", "對": "对", "號": "号", "紅": "红", "線": "线",
    "絆": "绊", "戀": "恋", "傷": "伤", "殺": "杀", "戰": "战", "鬥": "斗",
    "劍": "剑", "貓": "猫", "貝": "贝", "顏": "颜", "願": "愿", "靜": "静",
    "輕": "轻", "轉": "转", "櫻": "樱", "葉": "叶", "螢": "萤", "黃": "黄",
    "張": "张", "陳": "陈", "劉": "刘", "楊": "杨", "鄧": "邓", "謝": "谢",
    "鄭": "郑", "羅": "罗", "蘇": "苏", "許": "许", "吳": "吴", "孫": "孙",
    "趙": "赵", "蕭": "萧", "藝": "艺", "華": "华", "傑": "杰",
    "偉": "伟", "網": "网", "體": "体", "現": "现", "個": "个", "處": "处",
    "謙": "谦", "澤": "泽", "潔": "洁", "倫": "伦", "瀟": "潇", "灑": "洒",
    "鳴": "鸣", "凱": "凯", "鵬": "鹏", "遠": "远", "邊": "边", "詩": "诗",
    "韻": "韵", "麗": "丽", "彈": "弹", "憶": "忆", "駿": "骏", "瑋": "玮",
}))


def _nfkc(text: Any) -> str:
    value = unicodedata.normalize("NFKC", str(text or ""))
    # 平台歌手名常带拉丁重音（Beyoncé / Café 等）；NFKD 去掉组合符后
    # 与用户输入的无重音写法（Beyonce / Cafe）才能按同一首歌匹配。
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def normalize_search_text(text: Any) -> str:
    """搜索命中判断使用的统一文本规范：去重音、繁转简、小写。"""
    return _nfkc(text).translate(_TRAD_TO_SIMP).lower()


def clean_field(text: Any, *, strip_brackets: bool = False) -> str:
    """清掉首尾文件后缀、下划线和多余空白；可选去掉括号注释。"""
    value = _nfkc(text).replace("_", " ").strip()
    previous = None
    while value != previous:
        previous = value
        value = _FILE_EXT_RE.sub("", value).strip()
    if strip_brackets:
        value = _BRACKET_RE.sub(" ", value)
    return re.sub(r"\s+", " ", value).strip(" -–—·|")


def camel_split(text: Any) -> str:
    """把 ``fileEPlazma`` 这类连写拆为 ``file E Plazma`` 供备选搜索词使用。"""
    return re.sub(r"\s+", " ", _CAMEL_RE.sub(" ", _nfkc(text)).replace("_", " ")).strip()


def simplify_title(title: Any) -> str:
    """去括号副标题、常见文件词和孤立的单字母前缀，保留真正歌名。"""
    value = camel_split(clean_field(title, strip_brackets=True))
    tokens = re.findall(r"[A-Za-z0-9]+|[\u3400-\u9fff\u3040-\u30ff]+", value)
    meaningful = [
        token for token in tokens
        if not (token.isascii() and token.lower() in _GENERIC_LATIN)
        and not (token.isascii() and len(token) == 1)
    ]
    return " ".join(meaningful) or value.strip()


def _compact(text: Any, *, strip_brackets: bool = False) -> str:
    value = clean_field(text, strip_brackets=strip_brackets).translate(_TRAD_TO_SIMP).lower()
    return "".join(ch for ch in value if ch.isalnum())


_PLACEHOLDER_COMPACT = {_compact(item) for item in _PLACEHOLDER_ARTISTS}


def _contains_word(text: str, word: str) -> bool:
    """英文按词边界匹配，中文按子串匹配；避免 Alive 被当成 Live 版。"""
    if not word:
        return False
    if word.isascii():
        return re.search(
            r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", text
        ) is not None
    return word in text


def _is_non_artist_credit(text: Any) -> bool:
    """判断字段是否其实是“电影主题曲/OST”这类作品说明，而不是歌手名。"""
    lowered = _nfkc(text).translate(_TRAD_TO_SIMP).lower()
    return any(_contains_word(lowered, marker) for marker in _NON_ARTIST_MARKERS)


_CREDIT_TRIM = " \t\r\n-–—:：~～·|,，/\\"
_CREDIT_BOOK_END_RE = re.compile(r"\s*(?:《[^》]*》|〈[^〉]*〉)\s*$")
_CREDIT_BOOK_START_RE = re.compile(r"^\s*(?:《[^》]*》|〈[^〉]*〉)\s*")
_CREDIT_MARKERS_DESC = tuple(sorted(_NON_ARTIST_MARKERS, key=len, reverse=True))
_WORK_TYPE_COMPACT = {_compact(word) for word in _WORK_TYPE_WORDS}
_CREDIT_LABEL_RE = re.compile(
    r"^(?:歌手|演唱者|演唱|原唱|(?<![a-z])(?:artist|singer|vocalist|vocal)(?![a-z0-9]))\s*[:：]?\s*",
    re.IGNORECASE,
)
_CREDIT_SEPARATORS = {"/", "／", "、", ",", "，", "&", "＆", ";", "；", "|", "｜", "×", "✕"}
_CREDIT_MODIFIERS = {
    "中国区", "全球", "国际", "官方", "先行", "概念", "印象", "推广", "宣传",
    "定制", "独家", "联合", "特别", "青春", "毕业", "纪念", "年度", "贺岁", "主题",
    "电影", "电视剧", "动画", "动漫", "游戏", "广播剧", "网络剧", "影视剧",
    "纪录片", "综艺", "舞台剧", "音乐剧", "节目", "原声", "原声带", "配乐",
}


def _strip_credit_token(token: str) -> str:
    """去掉紧贴歌手名的“电影主题曲/OST”片段，保留前面真正的人名。"""
    token = token.strip(_CREDIT_TRIM)
    token = _WORK_TITLE_RE.sub("", token)
    token = _CREDIT_LABEL_RE.sub("", token, count=1)
    changed = True
    while token and changed:
        changed = False
        token = token.strip(_CREDIT_TRIM)
        low = token.translate(_TRAD_TO_SIMP).lower()
        for marker in _CREDIT_MARKERS_DESC:
            if marker.isascii():
                if re.search(r"(?<![a-z0-9])" + re.escape(marker) + r"$", low):
                    token = token[:len(token) - len(marker)]
                    changed = True
                    break
                if re.search(r"^" + re.escape(marker) + r"(?![a-z0-9])", low):
                    token = token[len(marker):]
                    changed = True
                    break
            elif low.endswith(marker):
                token = token[:-len(marker)]
                changed = True
                break
            elif low.startswith(marker):
                token = token[len(marker):]
                changed = True
                break
        if changed:
            continue
        stripped = _CREDIT_BOOK_END_RE.sub("", token)
        if stripped != token:
            token = stripped
            changed = True
            continue
        stripped = _CREDIT_BOOK_START_RE.sub("", token)
        if stripped != token:
            token = stripped
            changed = True
            continue
        low = token.translate(_TRAD_TO_SIMP).lower()
        for word in sorted(_WORK_TYPE_WORDS, key=len, reverse=True):
            if low.endswith(word):
                token = token[:-len(word)]
                changed = True
                break
            if low.startswith(word):
                token = token[len(word):]
                changed = True
                break
    token = token.strip(_CREDIT_TRIM + "的")
    if (
        not token
        or _is_non_artist_credit(token)
        or _compact(token) in _WORK_TYPE_COMPACT
        or token.translate(_TRAD_TO_SIMP).lower() in _CREDIT_MODIFIERS
    ):
        return ""
    return token


def _strip_artist_credits(text: Any) -> str:
    """从“周杰伦 电影主题曲”这类混合字段中剥离作品说明，不误删真正的歌手。"""
    value = clean_field(text)
    if not value:
        return ""
    value = _WORK_TITLE_RE.sub(" ", value)
    for marker in _CREDIT_MARKERS_DESC:
        if marker.isascii() and " " in marker:
            value = re.sub(
                r"(?<![a-z0-9])" + re.escape(marker) + r"(?![a-z0-9])",
                " ",
                value,
                flags=re.IGNORECASE,
            )
    kept: list[str] = []
    for token in value.split():
        if token in _CREDIT_SEPARATORS:
            kept.append(token)
            continue
        cleaned = _strip_credit_token(token)
        if cleaned:
            kept.append(cleaned)
    return " ".join(kept)


def _is_version_text(text: Any) -> bool:
    """判断括号/说明文字是否属于翻唱、伴奏、版本或制作角色信息。"""
    lowered = _nfkc(text).translate(_TRAD_TO_SIMP).lower()
    return any(_contains_word(lowered, word) for word in _ALIAS_BLOCK_WORDS)


def _annotation_chunks(text: Any) -> list[str]:
    """收集可能带版本标记的注释片段；不把完整歌名（如 Live Forever）当版本。"""
    value = clean_field(text)
    chunks = [match.group(0)[1:-1] for match in _BRACKET_RE.finditer(value)]
    tail = re.search(r"[\s\-–—:：~～]+([^\-–—:：~～()\[\]（）【】]+)$", value)
    if tail:
        chunks.append(tail.group(1))
    # “小尖尖伴奏版”“重生版”这类紧贴歌名、没有括号和空格的写法。
    if len(value) > 1 and value.endswith("版"):
        chunks.append(value[-8:])
    lowered = value.lower()
    for word in sorted(_VERSION_WORDS, key=len, reverse=True):
        if not word or word == "版" or len(value) <= len(word):
            continue
        if not lowered.endswith(word):
            continue
        prefix = value[:-len(word)]
        if word.isascii() and not _CJK_RE.search(prefix[-1:]):
            continue
        chunks.append(word)
        break
    return chunks


def _version_tags(text: Any) -> set[str]:
    """返回歌名/注释里明确出现的版本标签（live/cover/伴奏/remix 等）。"""
    tags: set[str] = set()
    for chunk in _annotation_chunks(text):
        lowered = _nfkc(chunk).translate(_TRAD_TO_SIMP).lower()
        for tag, words in _VERSION_TAG_WORDS:
            if any(_contains_word(lowered, word) for word in words):
                tags.add(tag)
    if tags:
        tags.add("version")
    return tags


def _without_version_annotations(title: Any) -> str:
    """去掉版本/制作说明括号，保留普通别名括号供歌手回退匹配。"""
    value = clean_field(title)
    return _BRACKET_RE.sub(
        lambda match: " " if _is_version_text(match.group(0)[1:-1]) else match.group(0),
        value,
    )


def _version_penalty(target_title: Any, candidate_tags: set[str]) -> float:
    """目标没要求的版本（或目标要求但候选缺失）只扣分，不直接判为跑偏。"""
    target_tags = _version_tags(target_title)
    if not target_tags and not candidate_tags:
        return 0.0
    if not target_tags:
        return 0.35
    if not candidate_tags:
        return 0.35
    penalty = 0.0
    if target_tags - candidate_tags:
        penalty += 0.35
    if candidate_tags - target_tags:
        penalty += 0.15
    return min(penalty, 0.6)


def _ost_base_text(title: Any) -> str:
    """把“歌名 电影《X》主题曲”截成主歌名文本，供搜索和回退比较。"""
    raw = clean_field(title)
    translated = raw.translate(_TRAD_TO_SIMP)
    lowered = translated.lower()
    if not any(_contains_word(lowered, marker) for marker in _OST_MARKERS):
        return ""
    positions: list[int] = []
    for marker in _OST_MARKERS:
        if marker.isascii():
            pattern = r"(?<![a-z0-9])" + re.escape(marker) + r"(?![a-z0-9])"
            positions.extend(match.start() for match in re.finditer(pattern, lowered) if match.start() > 0)
        else:
            start = 0
            while True:
                index = lowered.find(marker, start)
                if index < 0:
                    break
                if index > 0:
                    positions.append(index)
                start = index + 1
    for marker in _WORK_TYPE_WORDS:
        index = lowered.find(marker)
        if index > 0:
            positions.append(index)
    if not positions:
        return ""
    prefix = translated[:min(positions)]
    prefix = _WORK_TITLE_RE.sub(" ", prefix)
    prefix = _BRACKET_RE.sub(" ", prefix)
    prefix = prefix.strip(" -–—:：~～·|,，/（([【《〈")
    if not prefix or _compact(prefix) in {
        _compact(word) for word in _WORK_TYPE_WORDS + _OST_MARKERS
    }:
        return ""
    return prefix


def _ost_base_key(title: Any) -> str:
    """主歌名的比较键；平台只登记主标题时用来回退命中。"""
    text = _ost_base_text(title)
    return _compact(text) if text else ""


def title_keys(title: Any) -> list[str]:
    """返回原歌名与清洗后歌名的比较键，用于容忍括号注释和 fileE 前缀。"""
    raw = clean_field(title)
    keys: list[str] = []
    for value in (
        _compact(raw, strip_brackets=True),
        _compact(simplify_title(raw), strip_brackets=True),
        _compact(raw),
    ):
        if value and value not in keys:
            keys.append(value)
    for alias in _title_aliases(raw):
        if alias and alias not in keys:
            keys.append(alias)
    return keys


def _title_aliases(title: Any) -> list[str]:
    """给“中文主标题 + 拉丁副标题”和带 OST 说明的标题补主歌名比较键。"""
    raw = clean_field(title)
    aliases: list[str] = []
    match = _CJK_LATIN_SUBTITLE_RE.match(raw)
    if match:
        key = _compact(match.group(1))
        if key:
            aliases.append(key)
    ost_key = _ost_base_key(raw)
    if ost_key and ost_key not in aliases:
        aliases.append(ost_key)
    return aliases


def _title_score(target_keys: list[str], candidate_title: Any) -> float:
    candidate_keys = title_keys(candidate_title)
    if not target_keys or not candidate_keys:
        return 0.0
    best = 0.0
    for target in target_keys:
        for candidate in candidate_keys:
            if target == candidate:
                best = max(best, 1.0)
                continue
            shorter = min(len(target), len(candidate))
            if shorter >= 3 and (target in candidate or candidate in target):
                best = max(best, 0.86)
                continue
            # 拉丁字母歌名允许一个字母的拼写偏差（如 PLASMA / Plazma）。
            if target.isascii() and candidate.isascii() and shorter >= 4:
                ratio = SequenceMatcher(None, target, candidate).ratio()
                if ratio >= 0.80:
                    best = max(best, 0.62 + 0.2 * ratio)
                    continue
            # 中文长歌名允许一两个字的 OCR/异体差异，但分数明显低于包含关系。
            if not target.isascii() and not candidate.isascii() and shorter >= 5:
                ratio = SequenceMatcher(None, target, candidate).ratio()
                if ratio >= 0.85:
                    best = max(best, 0.55 + 0.2 * ratio)
    return best


def _split_artist_segments(text: str) -> list[str]:
    """按顶层分隔符切歌手串；括号内的斜杠等不拆。"""
    segments: list[str] = []
    start = 0
    depth = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char in "([（【":
            depth += 1
        elif char in ")]）】":
            if depth > 0:
                depth -= 1
        elif depth == 0:
            match = _ARTIST_SPLIT_RE.match(text, index)
            if match and match.end() > index:
                segments.append(text[start:index])
                index = match.end()
                start = index
                continue
        index += 1
    segments.append(text[start:])
    return [segment for segment in segments if segment.strip()]


def _base_artist_groups(text: str) -> list[list[str]]:
    """把无括号的歌手文本拆成 group：一个 group 是同一歌手的多个等价写法。"""
    value = re.sub(r"\s+", " ", _nfkc(text).strip())
    if not value:
        return []
    compacts = [_compact(token) for token in value.split(" ") if token]
    compacts = [compact for compact in compacts if compact]
    if not compacts:
        return []
    if len(compacts) == 1:
        return [[compacts[0]]]
    cjk_flags = [bool(_CJK_RE.search(compact)) for compact in compacts]
    latin_flags = [bool(_LATIN_RE.search(compact)) for compact in compacts]
    if all(cjk_flags):
        # “梁静茹 卢广仲”“周杰伦 费玉清”：空格分隔的两个中文名是合作歌手，
        # 不能让其中单人名命中原唱候选；每个名字独立计分。
        return [[compact] for compact in compacts]
    if any(cjk_flags) and any(latin_flags):
        # “G.E.M. 邓紫棋”“A-Lin 黄丽玲”：中英混排通常是同一歌手的别名。
        alternatives = compacts + [_compact(value)]
        return [list(dict.fromkeys(alternatives))]
    # “Taylor Swift”这类纯英文名必须整体比较，不能拆成两个歌手。
    return [[_compact(value)]]


def _is_artist_annotation(inner: str, context_keys: set[str]) -> bool:
    """括号里是专辑/作品名、版本说明或中英副标题时，不当作歌手别名。"""
    inner = _strip_artist_credits(inner)
    if not inner:
        return True
    if _is_version_text(inner) or _is_non_artist_credit(inner):
        return True
    key = _compact(inner)
    if not key or key in context_keys:
        return True
    raw_inner = _nfkc(inner)
    return bool(_CJK_RE.search(raw_inner) and _LATIN_RE.search(raw_inner.lower()))


def _artist_groups(artist: Any, *, titles: tuple[Any, ...] = (), album: Any = "") -> list[list[str]]:
    """把歌手字段解析为若干歌手组；组内是别名，组间是合作歌手（需全部命中）。"""
    raw = _nfkc(artist).translate(_TRAD_TO_SIMP).lower()
    raw = _WORK_TITLE_RE.sub(" ", raw)
    raw = re.sub(r"(?<![a-z0-9])n\s*/\s*a(?![a-z0-9])", " ", raw, flags=re.IGNORECASE)

    context_keys: set[str] = set()
    for value in tuple(titles) + ((album,) if album else ()):
        if not value:
            continue
        context_keys.update(title_keys(value))
        context_keys.update(_title_aliases(value))

    groups: list[list[str]] = []
    for segment in _split_artist_segments(raw):
        segment = segment.strip()
        if not segment:
            continue
        base = _BRACKET_RE.sub(" ", segment)
        base = _strip_artist_credits(base)
        brackets = [match.group(0)[1:-1].strip() for match in _BRACKET_RE.finditer(segment)]
        base_key = _compact(base)
        if base_key and (base_key in _PLACEHOLDER_COMPACT or _is_non_artist_credit(base)):
            continue
        segment_groups = _base_artist_groups(base) if base_key else []
        inner_alternatives: list[str] = []
        for inner in brackets:
            if not inner:
                continue
            # “薛之谦 (feat. 韩红)”里的 feat. 是合作标注而不是英文副标题，
            # 先剥掉前导 feat/with/x 再判断括号内容，避免被中英混排规则误丢。
            inner_clean = re.sub(
                r"^\s*(?:feat\b\.?|ft\b\.?|featuring\b|with\b|x\b|&)\s*",
                "",
                inner,
                flags=re.IGNORECASE,
            ).strip()
            if not inner_clean or _is_artist_annotation(inner_clean, context_keys):
                continue
            for group in _artist_groups(inner_clean, titles=titles, album=album):
                for alternative in group:
                    if alternative not in inner_alternatives:
                        inner_alternatives.append(alternative)
        if segment_groups and inner_alternatives:
            # 别名附着到该段的最后一个歌手组（如“薛之谦 (Joker Xue)”
            # “薛之谦 (feat. 韩红)”），并补完整合并形式兼容旧歌单写法。
            last = segment_groups[-1]
            principal = last[0]
            for alternative in inner_alternatives:
                if alternative not in last:
                    last.append(alternative)
                combined = principal + alternative
                if combined not in last:
                    last.append(combined)
        elif not segment_groups and inner_alternatives:
            segment_groups = [list(dict.fromkeys(inner_alternatives))]
        groups.extend(segment_groups)

    unique: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for group in groups:
        cleaned = list(dict.fromkeys(item for item in group if item))
        key = tuple(cleaned)
        if cleaned and key not in seen:
            seen.add(key)
            unique.append(cleaned)
    return unique


def _artist_parts(artist: Any) -> list[str]:
    return [alternative for group in _artist_groups(artist) for alternative in group]


def is_placeholder_artist(artist: Any) -> bool:
    """歌手字段为空或是 Unknown Artist 之类的占位写法。"""
    return not _artist_parts(artist)


def _artist_part_match(target: str, candidate: str) -> bool:
    """歌手片段比较：2 字母缩写只接受精确相等，较长名字才允许包含／别名写法。"""
    if not target or not candidate:
        return False
    if target == candidate:
        return True
    if min(len(target), len(candidate)) < 3:
        return False
    return target in candidate or candidate in target


def _artist_score(
    target_artist: Any,
    candidate_artist: Any,
    candidate_title: Any = "",
    *,
    target_title: Any = "",
    candidate_album: Any = "",
) -> float:
    context_titles = (target_title, candidate_title)
    targets = _artist_groups(target_artist, titles=context_titles, album=candidate_album)
    if not targets:
        return 0.5
    candidates = _artist_groups(candidate_artist, titles=context_titles, album=candidate_album)
    title_compact = _compact(candidate_title)
    if not candidates:
        # 候选没有可靠歌手信息（空字段或 Unknown Artist 等占位）：既不能确认也不能
        # 否认，给中性分而不是拿去过滤候选。
        return 0.5
    matched = 0.0
    for target_group in targets:
        qualities: list[float] = []
        for target in target_group:
            for candidate_group in candidates:
                for candidate in candidate_group:
                    if _artist_part_match(target, candidate):
                        qualities.append(1.0 if target == candidate else 0.72)
        if qualities:
            matched += max(qualities)
    if matched > 0:
        # 目标歌手全部命中得 1.0；只命中部分（如“薛之谦/韩红”只查到韩红）按比例给分。
        return 0.55 + 0.45 * matched / len(targets)
    # 候选歌名里内嵌的歌手（如“不是我不明白 - 梁静茹 _ 卢广仲”）可以作为歌手依据；
    # 但“(Cover 周杰伦)”明确说明周杰伦是原作而不是演唱者，不能据此算命中。
    title_compact = _compact(_without_version_annotations(candidate_title))
    if title_compact and any(
        _artist_part_match(target, title_compact)
        for group in targets
        for target in group
    ):
        return 0.55
    return 0.0


def _embedded_artist_keys(title: Any, target_artist: Any, candidate_artist: Any) -> list[str]:
    """目标歌名粘了候选歌手名/专辑名（如“高尚 薛之谦（渡 The Crossing）”）时补歌名键。"""
    if _artist_groups(target_artist):
        return []
    candidate_groups = _artist_groups(candidate_artist)
    candidate_names = {
        alternative
        for group in candidate_groups
        for alternative in group
        if len(alternative) >= 2 and (not alternative.isascii() or len(alternative) >= 3)
    }
    if len(candidate_groups) > 1:
        merged = "".join(group[0] for group in candidate_groups if group)
        if merged:
            candidate_names.add(merged)
    if not candidate_names:
        return []
    keys: list[str] = []
    for value in (clean_field(title), clean_field(title, strip_brackets=True)):
        text = value.translate(_TRAD_TO_SIMP)
        tokens = re.findall(r"[A-Za-z0-9]+|[\u3400-\u9fff\u3040-\u30ff]+", text)
        if len(tokens) < 2:
            continue
        remaining = list(tokens)
        removed = False
        while remaining and _compact(remaining[-1]) in candidate_names:
            remaining.pop()
            removed = True
        if removed and remaining:
            key = _compact(" ".join(remaining))
            if key and key not in keys:
                keys.append(key)
        remaining = list(tokens)
        removed = False
        while remaining and _compact(remaining[0]) in candidate_names:
            remaining.pop(0)
            removed = True
        if removed and remaining:
            key = _compact(" ".join(remaining))
            if key and key not in keys:
                keys.append(key)
    return keys


def _candidate_forms(candidate: dict[str, Any], title: Any, artist: Any) -> list[tuple[str, str]]:
    """候选名里内嵌“歌手 - 歌名”时，补充拆分后的 (title, artist) 组合。

    平台候选的 ``name`` 偶尔自带歌手（如 ``AI - 薛之谦``），只按整串歌名比较会被
    当成长标题，导致正确候选被过滤。原始 form 始终保留，拆分 form 只用于补救。
    """
    name = candidate.get("name") or ""
    artists = candidate.get("artists") or ""
    forms: list[tuple[str, str]] = [(name, artists)]
    match = _INLINE_CREDIT_RE.match(clean_field(name))
    if not match:
        return forms
    left, right = match.group(1).strip(), match.group(2).strip()
    targets = _artist_parts(artist)
    candidate_parts = _artist_parts(artists)
    left_parts = _artist_parts(left)
    right_parts = _artist_parts(right)

    def _is_artist_side(parts: list[str]) -> bool:
        if not parts:
            return False
        if targets and any(_artist_part_match(t, p) for t in targets for p in parts):
            return True
        return bool(candidate_parts and any(_artist_part_match(c, p) for c in candidate_parts for p in parts))

    # 歌名 - 歌手 的正常顺序：右半能对上目标歌手或候选自身歌手字段。
    # 但候选自带 artists 字段与内嵌右半冲突时（如 name="嘉宾 - 张远"、
    # artists="梁静茹"），不能用内嵌切分覆盖字段，否则同名翻唱会被当成原唱。
    if _is_artist_side(right_parts) and (
        not candidate_parts
        or any(
            _artist_part_match(c, p)
            for c in candidate_parts
            for p in right_parts
        )
    ):
        forms.append((left, right))
    # 歌手 - 歌名 的反向顺序：左半对得上目标歌手，右半就是歌名。
    if targets and left_parts and any(_artist_part_match(t, l) for t in targets for l in left_parts):
        if _title_score(title_keys(title), right) > 0:
            forms.append((right, left))
    # 歌名 - 歌手（或歌名 - 副标题）：左半已经对上目标歌名时，右半可当歌手；
    # 若候选自带 artists 字段则优先以字段为准，避免把副标题误当歌手。
    if left and _title_score(title_keys(title), left) > 0:
        forms.append((left, artists if _artist_parts(artists) else right))
    # 去重
    unique: list[tuple[str, str]] = []
    for form in forms:
        if form not in unique:
            unique.append(form)
    return unique


def candidate_relevance(
    candidate: dict[str, Any],
    title: Any,
    artist: Any = "",
    *,
    relaxed: bool = False,
    allow_inline_credit: bool = True,
) -> float | None:
    """候选与目标歌曲的相关度；0 表示跑偏，None 表示不应展示。

    ``allow_inline_credit=False`` 时只看候选自带的 name/artists 字段，
    不从“歌名 - 歌手”这类内嵌写法的 name 里反推新的切分组合；
    用于比较“歌名/歌手”两种顺序哪一个与平台返回字段更直接吻合。
    """
    has_artist = bool(_artist_parts(artist))
    candidate_album = candidate.get("album") or ""
    target_base = title_keys(title)
    for alias in _title_aliases(title):
        if alias not in target_base:
            target_base.append(alias)
    best: float | None = None
    forms = (
        _candidate_forms(candidate, title, artist)
        if allow_inline_credit
        else [(candidate.get("name") or "", candidate.get("artists") or "")]
    )
    for candidate_name, candidate_artist in forms:
        target_keys = list(target_base)
        for key in _embedded_artist_keys(title, artist, candidate_artist):
            if key not in target_keys:
                target_keys.append(key)
        title_score = _title_score(target_keys, candidate_name)
        if title_score <= 0:
            continue
        artist_score = _artist_score(
            artist,
            candidate_artist,
            candidate_name,
            target_title=title,
            candidate_album=candidate_album,
        )
        candidate_version_tags = _version_tags(candidate_name)
        if has_artist and artist_score <= 0:
            # 同名不同歌手只在明确标注翻唱/伴奏等版本时保留，避免同名异曲被当原曲。
            if title_score < 0.95 or not candidate_version_tags:
                if not relaxed:
                    continue
                # 放宽模式（严格筛选后该平台没有任何候选时才启用）：保留同名但歌手对不上的候选，
                # 排在歌手吻合的候选项后面，让用户自己核对。
                artist_score = 0.05
            else:
                artist_score = 0.25
        score = round(
            2.5 * title_score
            + 1.5 * artist_score
            - _version_penalty(title, candidate_version_tags),
            3,
        )
        score = max(score, 0.0)
        if best is None or score > best:
            best = score
    return best


def rank_candidates(
    candidates: list[dict[str, Any]],
    title: Any,
    artist: Any = "",
    *,
    relaxed: bool = False,
) -> list[dict[str, Any]]:
    """过滤跑偏结果，并把歌名、歌手都吻合的版本排在前面。"""
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for index, candidate in enumerate(candidates):
        score = candidate_relevance(candidate, title, artist, relaxed=relaxed)
        if score is not None:
            scored.append((score, -index, candidate))
    scored.sort(key=lambda part: (part[0], part[1]), reverse=True)
    return [candidate for _, _, candidate in scored]


def _query_artist_text(artist: Any) -> str:
    """搜索词里的歌手：去掉专辑/版本括号和占位符，合作歌手用空格分隔。"""
    value = _strip_artist_credits(clean_field(artist, strip_brackets=True))
    value = re.sub(r"(?<![a-z0-9])n\s*/\s*a(?![a-z0-9])", " ", value, flags=re.IGNORECASE)
    names: list[str] = []
    for piece in _ARTIST_SPLIT_RE.split(value):
        piece = _strip_artist_credits(clean_field(piece))
        if piece and _artist_parts(piece):
            names.append(piece)
    return " ".join(names)


def build_search_queries(title: Any, artist: Any = "", fallback_query: Any = "") -> list[str]:
    """生成按优先级排列的有限搜索词，全部做去重。"""
    raw_title = clean_field(title)
    raw_artist = clean_field(artist)
    raw_query = clean_field(fallback_query)
    clean_artist = _query_artist_text(raw_artist)

    queries: list[str] = []

    def add(text: str) -> None:
        value = re.sub(r"\s+", " ", str(text or "")).strip()
        if value and value.lower() not in {item.lower() for item in queries}:
            queries.append(value)

    short_title = clean_field(raw_title, strip_brackets=True)
    # 歌名没有括号、但紧跟“电影《X》主题曲”这类 OST 说明时，优先搜主歌名；
    # 严格模式只尝试前两条查询，所以第二候选必须给出不同的歌名写法。
    ost_text = _ost_base_text(raw_title)
    simple_title = simplify_title(raw_title)
    fallback_title = ""
    if ost_text and ost_text != raw_title:
        fallback_title = ost_text
    if not fallback_title and short_title and short_title != raw_title:
        fallback_title = short_title
    if not fallback_title:
        subtitle_match = _CJK_LATIN_SUBTITLE_RE.match(clean_field(raw_title))
        if subtitle_match:
            fallback_title = clean_field(subtitle_match.group(1))
    if not fallback_title and simple_title and simple_title != raw_title:
        fallback_title = simple_title

    if raw_title:
        add(f"{raw_title} {clean_artist}")
    # 第二候选优先换歌名写法；若第一候选因为多了歌手而无法命中平台精确搜索，
    # 第二条应当能退回纯歌名，而不是被去重掉。
    second_title = (
        fallback_title
        if fallback_title and _compact(fallback_title) != _compact(raw_title)
        else ""
    )
    if second_title:
        add(f"{second_title} {clean_artist}")
    elif clean_artist:
        add(raw_title)
    if raw_query:
        add(raw_query)

    if fallback_title and fallback_title != second_title:
        add(f"{fallback_title} {clean_artist}")
    if simple_title:
        add(f"{simple_title} {clean_artist}")
    # 最后再试一次纯歌名：QQ 建议接口对“歌名 歌手”往往只返回 1 条，纯歌名反而能带回更多候选。
    if fallback_title and fallback_title != second_title:
        add(fallback_title)
    elif simple_title:
        add(simple_title)
    elif raw_title:
        add(raw_title)

    # 如果没有歌名/歌手（手动搜索），仍尝试清理括号与拆 camelCase 的版本。
    if not raw_title and raw_query:
        add(clean_field(camel_split(clean_field(raw_query, strip_brackets=True))))
        add(camel_split(raw_query))

    return queries[:5]
