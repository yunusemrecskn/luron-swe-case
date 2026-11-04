"""Common Turkish names and surnames, lower case. A safety net for names that appear
outside an answer to "what is your name?". Words that are also everyday words
(umut, deniz) only match when capitalised, which masking.py checks.
"""

FIRST_NAMES = frozenset("""
abdullah adem adnan ahmet akif alev ali alper alperen altan arda arif arzu aslı asya ata atakan ayla aylin aynur
ayşe ayşegül aysel aysun aytaç ayhan aziz bahar baran barış başak batuhan bayram bekir belgin belma berat berk
berkay berna betül beyza bilal bilge birol burak burcu burhan büşra bülent cansu cem cemal cemil cengiz ceren cihan
cumhur çağatay çağla çağrı çetin dağhan damla defne demet deniz derya dilan dilara dilek doğan doğukan duygu ebru
ece ecem eda edip efe ekin ekrem elif emel emin emine emir emre enes engin erdal erdem eren ergün erhan erkan erol
ersin ertan ertuğrul esma esra evren eylem eyüp ezgi fadime fahri faruk fatih fatma ferdi feride feyza figen fikret
filiz fırat fuat furkan funda gamze gizem gökhan gökçe göksel gönül görkem gül gülay gülşah gülşen gürkan güven
habib hacer hakan hakkı halil halime hamdi hamza handan hande hasan hatice havva hayati hayriye hilal hülya hüseyin
ibrahim ilayda ilhan ilker ilknur irem ismail işıl kaan kadir kamil kemal kenan kerem kerim kübra koray korhan
kubilay kudret lale latif leyla levent mahmut mehmet melek melike melih melis meltem meral merve mert mesut metin
mine muhammed muhammet murat musa mustafa mutlu müge nazlı nazmi necati necla nedim nevin nihal nihat nil nisa nur
nuran nuray nuri nurullah oğuz oğuzhan okan onur orhan osman ozan ömer önder özge özgür özkan özlem pelin pınar
rabia ramazan rana rıza recep sabri sadık selçuk selen selim selin selma semih semra sena serap serdar seren serhat
serkan sevda sevgi sevim sevinç seyfi sibel sinan sedat sefa sezgin sezer sıla simge sinem soner songül suat süleyman
sümeyye şahin şebnem şenol şerif şeyma şule şükrü taha tahir talha tamer taner tarık tayfun tekin tolga tolgahan
tuba tuğba tuğçe tuna tunç turan turgay turgut tülay tümay türkan ufuk uğur ulaş umut utku ümit ünal vedat veli
volkan yağız yağmur yakup yalçın yasemin yasin yavuz yeliz yeşim yılmaz yiğit yunus yusuf yüksel zafer zehra zekai
zeki zerrin zeynep ziya züleyha
""".split())

SURNAMES = frozenset("""
acar akar akbaş akın akkaya akkuş aksoy aktaş aktürk alkan altın altıntaş altun arslan aslan aslantaş atalay ateş
avcı aydemir aydın aydoğan ayhan baki balcı baran başaran bayrak bayram bozkurt bulut büyük can candan çakır çakmak
çalışkan çelik çetin çiftçi çoban coşkun demir demirci demirel demirtaş dinç doğan dursun duman ekici elmas erdem
erdoğan eren erol ertürk esen gök gökçe gül gümüş güler güneş günay güven güzel işık kaçar kahraman kalkan kaplan
kara karaca karadağ karakaya karakuş karataş kaya kayacan keskin kılıç kılınç kızıl kocaman koç korkmaz köse kurt
kuru mutlu oğuz öz özcan özdemir özkan öztürk polat sağlam sarı savaş sevinç sezer şahin şen şener şimşek sönmez
sökmen tan taş taşkın tekin temiz topal toprak tuna turan tunç türk uçar uysal uzun ünal ünlü vural yalçın yaman
yavuz yazıcı yıldırım yıldız yılmaz yücel yüksel zengin
""".split())

# Names that are also everyday Turkish words. Only ever masked when capitalised, so that
# "umut ediyoruz" stays readable while "Umut Şahin" does not.
EVERYDAY_WORDS = frozenset("""
acar akar alev altın altun aslan ata ateş bahar baki balcı baran barış bayrak bayram bilge bulut büyük can candan
cem çakır çakmak çalışkan çiftçi çoban deniz demir derya dinç doğan duman dursun elmas esen evren gök gül gümüş
güler güneş güven güzel ılgın işık kaçar kahraman kalkan kaplan kara karaca kaya keskin kılıç kızıl koç köse kurt
kuru lale melek mutlu nur ozan öz pınar polat sağlam sarı savaş sevgi sevinç sıla şen tan taş tekin temiz toprak
turan türk uçar umut uzun ünlü vural yağmur yaman yavuz yazıcı yıldız yücel yüksel zafer zengin
""".split())
