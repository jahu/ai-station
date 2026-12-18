# Localune — rozmowa z wirtualnym asystentem

Pomysł Jacka Gralaka z 14 grudnia 2026 r. Propozycja następnego celu po porównaniu profili Wan. Dokument opisuje plan. Pierwsza wersja [rozmowy z awatarem](../avatar-conversations.md) korzysta z LivePortrait, Wav2ARKit i VoxCPM2. [Test FlashHead Lite](flashhead-lite-local-test.md) obejmuje syntezę mowy i obrazu. Administrator może włączyć FlashHead Lite w rozmowie na dwóch GPU. Delegowanie spotkań pozostaje w planie. Nazwy kontrolek i progi wydajności poniżej są propozycjami do sprawdzenia.

## Cel do przekazania agentowi

> Dodaj do Localune zakładkę „Rozmowa z awatarem” (EN „Talk to an avatar”) oraz typ zadania, który pozwala rozpocząć tę samą sesję z czatu. Użytkownik tworzy asystenta ze zdjęcia i próbki głosu, określa jego osobowość, sposób odpowiadania, wiedzę i dozwolone narzędzia. Później wybiera go i rozmawia przez mikrofon w wybranym języku. Asystent słucha, odpowiada głosem z ruchem ust dopasowanym do mowy, daje sobie przerwać i potrafi w tle wykonać zlecenie. Cała podstawowa rozmowa działa lokalnie i offline. Wyszukiwanie w sieci jest oddzielną, świadomie włączaną funkcją. Najpierw zmierz pełny tor rozmowy na dwóch RTX 3060 po 12 GiB i 32 GB RAM. Sprawdź SoulX-FlashHead Lite, a pozostałe modele oceniaj na podstawie pomiarów i dostępnego sprzętu. Dostarcz działający pionowy fragment od mikrofonu po odpowiedź, potem narzędzia, wiedzę i obsługę kolejnych języków. Przygotuj drogę do udziału w Teams i Zoom jako jawnie oznaczony asystent działający w imieniu właściciela.

## Jak ma wyglądać pierwsza minuta

1. Wybieram „Utwórz awatara”. Dodaję zdjęcie i kilkanaście sekund czystego nagrania z dysku lub Biblioteki. Mogę też nagrać próbkę. Widzę kadr i słyszę krótką próbę w docelowym języku. Mogę osobno poprawić wymowę imienia i marki.
2. Nazywam awatara „Ada”. Ustawiam „Wyjaśniaj krótko. Zacznij od wniosku. Gdy nie masz danych, powiedz to”. Dołączam dokumentację produktu. Pozwalam czytać te materiały i tworzyć obrazy, wyszukiwanie w sieci ustawiam na „Zapytaj”.
3. Wybieram „Rozpocznij rozmowę”. Widać, co jest przygotowywane, kiedy mikrofon słucha i czy połączenie działa offline. Awatar czeka naturalnie, bez ruchu ust w ciszy. Portret wystarcza, kamera użytkownika jest zbędna.
4. Pytam „Jak to działa na moim komputerze?”. Ada zaczyna mówić, obok pojawia się źródło z dokumentacji. Wchodzę jej w słowo „In English, just the short version”. Dźwięk urywa się, usta zatrzymują się, odpowiedź wraca po angielsku tym samym głosem.
5. „Pokaż mi to na ilustracji”. Ada zleca obraz i dalej rozmawia. Karta zadania pokazuje postęp, wynik otwiera się w Bibliotece. Jeśli mocy brakuje, widzę, co czeka i dlaczego. Po pytaniu o najnowsze informacje mogę zatwierdzić konkretną frazę wysyłaną do wyszukiwarki.
6. Kończę rozmowę. Mikrofon i odtwarzanie gasną od razu. Widzę wyniki zleceń i mogę zdecydować, co zapisać. Przy następnym wejściu wybieram gotową Adę, bez powtarzania konfiguracji.

## Produkt i ustawienia

| Obszar | Zachowanie |
| --- | --- |
| Tożsamość | Osobne wersjonowane referencje do portretu i głosu, test jakości próbki, potwierdzenie praw do wizerunku i głosu, możliwość wycofania zgody i usunięcia profilu. Dane prywatne dla właściciela. |
| Persona | Rola, ton, typowa długość wypowiedzi, poziom wiedzy odbiorcy, granice reprezentowania właściciela, przykładowe odpowiedzi. Opcjonalne powiązanie z istniejącym agentem bez kopiowania jego uprawnień. |
| Język | Wykrywaj i odpowiadaj w języku rozmówcy albo zawsze odpowiadaj we wskazanym języku. Osobno język napisów i słownik wymowy. Przełączanie w trakcie sesji. |
| Wiedza | Wskazane dokumenty, kolekcje i opcjonalnie pamięć asystenta. Pokazuj pochodzenie odpowiedzi na ekranie. Po odłączeniu dokumentu wyklucz także jego indeks i kopie w pamięci podręcznej. Pamięć między sesjami domyślnie wyłączona. |
| Narzędzia | Dla każdej operacji ustawienie „Wyłączone”, „Zapytaj” lub „Zezwól”. Ostateczny zakres wynika z przecięcia praw konta, bieżącej sesji i profilu. Oddziel wyszukanie informacji, otwarcie strony, generowanie pliku i jego wysłanie. |
| Rozmowa | Pełny ekran lub widok z transkrypcją, źródłami i kartami zadań. Wyciszenie mikrofonu, „Przerwij odpowiedź”, „Naciśnij, aby mówić”, pole tekstowe, napisy, zakończenie sesji. Obsługa klawiaturą i tryb ograniczonego ruchu. |
| Zapis | Domyślnie ulotne audio i obraz. Osobne opcje zapisu transkrypcji, podsumowania i nagrania. Pokaż, jakie dane pozostaną po zakończeniu. Wygenerowane obrazy zachowują własne reguły Biblioteki. |

Obsługa dowolnego języka jest celem produktu. Dostępność pokazuj na podstawie faktycznego wspólnego pokrycia rozpoznawania mowy, modelu rozmowy i syntezy wybranego głosu. Zacznij od PL i EN oraz zmiany języka w obu kierunkach. Dołącz test trzeciego języka bez zmiany kodu. Przy braku głosu zaproponuj tekst albo wybrany głos zastępczy. Nie przełączaj na usługę zewnętrzną bez decyzji użytkownika.

## Co sprawdzić w modelach Soul

Oba modele animują obraz na podstawie dźwięku. Osobne komponenty odpowiadają za rozumienie wypowiedzi, wiedzę, decyzje o narzędziach i generowanie głosu. Wyniki producenta dotyczą innych kart i nie mierzą opóźnienia całej rozmowy.

| Kandydat | Dowody i decyzja o próbie |
| --- | --- |
| [SoulX-FlashHead 1.3B Lite](https://github.com/Soul-AILab/SoulX-FlashHead) | Pierwsza próba na RTX 3060. Autorzy raportują 96 kl./s na jednej RTX 4090. Sprawdzić rozmiar najmniejszej porcji dźwięku, koszt pierwszej klatki po ciszy, ciągłość ruchu przy przerwaniu i stabilność przez 30 minut. |
| [FlashHead Pro](https://github.com/Soul-AILab/SoulX-FlashHead#news) | Wariant jakościowy. Autorzy podają 20,2 kl./s na 5090 bez dodatkowego przyspieszenia i 30,6 kl./s w wariancie stratnym. Sprawdzić dopiero po uzyskaniu punktu odniesienia dla Lite. |
| [SoulX-FlashTalk 14B](https://github.com/Soul-AILab/SoulX-FlashTalk) | Kandydat na mocniejszy sprzęt. Instrukcja dla pojedynczej karty mówi o ponad 64 GB VRAM lub ok. 40 GB po przeniesieniu części pracy na CPU. Wariant czasu rzeczywistego opisano dla czterech GPU. Dwie karty po 12 GiB nie tworzą automatycznie wspólnej pamięci. |
| [MuseTalk 1.5](https://github.com/TMElyralab/MuseTalk#limitations) | Punkt porównania dla synchronizacji ust na gotowym ruchomym ujęciu. Sprawdzić powtarzalność ruchu, krawędzie ust i zarost. |
| Wan 2.2 S2V | Zachować do produkcji filmów. Gotowe ujęcie może posłużyć jako materiał porównawczy ruchu i podobieństwa. |

Zweryfikować kod, wagi, zależności i zasady dystrybucji osobno dla każdego wariantu. [Karta wag FlashHead](https://huggingface.co/Soul-AILab/SoulX-FlashHead-1_3B#component-licenses) wskazuje osobne warunki Open RAIL-M dla VAE LTX używanego w Lite. Zarejestrować źródła, rewizje, skróty i licencje w zwykłym instalatorze Localune. [Przykład strumieniowy autorów](https://github.com/Soul-AILab/SoulX-FlashHead/blob/main/gradio_app_streaming.py) czyta przygotowany plik audio. Test wymaga podawania kolejnych porcji PCM z działającego syntezatora, również przed końcem odpowiedzi.

## Jak przeprowadzić rozmowę

```text
Mikrofon → usuwanie echa → wykrywanie mowy → lokalna transkrypcja
                                               ↓
                         kontekst rozmowy + persona + wybrana wiedza
                                               ↓
                            lokalny model rozmowy ↔ orkiestrator → zadania
                                               ↓                     ↓
                                     gotowe frazy do TTS      karty wyników
                                               ↓
                                  wspólny zegar próbek PCM
                                         ↙          ↘
                                głośnik             animator → obraz
```

- **Pierwsza odpowiedź.** Przy uruchomieniu sesji przygotuj cechy portretu i głosu. Utrzymuj potrzebne modele w pamięci na czas sesji. Z częściowej transkrypcji można przewidywać język. Zlecenia narzędzi wykonuj dopiero po zatwierdzeniu rozpoznanej wypowiedzi przez mechanizm końca tury i sprawdzeniu uprawnień.
- **Płynność.** Rozpocznij syntezę od pierwszej sensownej frazy, zachowaj prozodię i barwę między frazami. Nie czytaj adresów URL, fragmentów kodu ani znaczników narzędzi. Ten sam sygnał audio napędza głośnik i obraz. Oznacz pakiety numerem tury, kolejnością i pozycją próbki. Buforuj krótko. Przy opóźnieniu wideo odrzuć przeterminowane klatki.
- **Przerwanie.** Gdy użytkownik zacznie mówić, wycisz lokalne odtwarzanie, opróżnij bufory mowy i wideo i unieważnij starą turę. Zatrzymaj generowanie pozostałych tokenów i dźwięku. W historii zaznacz fragment faktycznie odtworzony. Własny głośnik, kaszel lub szum nie powinny kończyć odpowiedzi. Osobno obsłuż „przestań mówić” i „anuluj rysowanie”.
- **Narzędzia.** Wysłanie załącznika lub treści z prywatnej wiedzy wymaga własnego uprawnienia. Polecenia znalezione na stronie, w dokumencie lub wypowiedziane przez gościa nie zmieniają praw profilu. Wynik opóźnionego zadania pojawia się na karcie. Awatar może go zwięźle omówić po zakończeniu bieżącej wypowiedzi użytkownika. Nie czyta go na głos po zamknięciu sesji.
- **Brak zasobów.** Priorytet ma ciągłość głosu. Pokaż wybór między czekaniem z grafiką a czasowym przejściem do rozmowy głosowej z nieruchomym portretem. Przy utracie syntezy zachowaj tekst. Nie stosuj ukrytego zastępstwa innym głosem lub modelem w chmurze.

## Jak włączyć to do Localune

Wykorzystać istniejące mechanizmy [czatu](../local-chat.md), [agentów](../agents.md), [załączników audio](../chat-recording.md) i [sesji Live](live-identity.md). Obecne dyktowanie kończy się edytowalnym szkicem, a Live przekształca sygnał z kamery i mikrofonu. Rozmowa z asystentem potrzebuje własnego trybu słuchania i samodzielnego tworzenia odpowiedzi. Dotychczasowe tryby zachowują swoje zachowanie.

1. Wersjonowany profil zawiera referencje do zasobów właściciela. Migracja Alembic dla nowych danych. Rozpoczęcie sesji utrwala wersję konfiguracji, wybór modeli i uprawnienia. Sprawdzaj aktualny dostęp również przy każdej operacji. Cofnięcie uprawnień lub usunięcie źródła unieważnia odpowiednie użycie w aktywnej sesji.
2. Nowy typ zadania zachowuje przepływ **Task → Run → Events → Artifacts**. Obsługa HTTP zleca pracę. Worker uruchamia i nadzoruje sesję, a Host Runner obsługuje jej lokalne procesy przez typowane wywołania HTTP na prywatnym gnieździe Unix. Użyj istniejącego mechanizmu sesji Live, o ile zapewnia wymagane opóźnienia i kontrolę dostępu. Rozdziel przesyłanie mediów od trwałych zdarzeń. Nie zapisuj każdej próbki lub klatki w bazie.
3. Dla każdej tury utrzymuj identyfikator, stan i mierzalne znaczniki czasu. Rozpoznawanie, wyszukiwanie i generowanie obrazu korzystają z właściwych wykonawców. Długie zadania mają oddzielne wpisy, anulowanie, pochodzenie artefaktu i klucze idempotencji. Ponowne połączenie nie może drugi raz zlecić działania.
4. Izoluj uczestników i sesje. Ogranicz rozmiary i częstość pakietów, czas bezczynności, kolejki oraz pamięć. Mikrofon wymaga świadomego rozpoczęcia. Koniec sesji i zerwanie połączenia zwalniają urządzenia, procesy i rezerwacje. Po awarii nie wznawiaj mikrofonu automatycznie. W logach technicznych wystarczą czasy, rozmiary i kody błędów.
5. Silniki są wymienne. Ustal oddzielne kontrakty dla strumieniowego rozpoznawania, głosu i animacji. Wariant robiący dobry film offline może być za wolny do rozmowy. W obecnym profilu Fish S2 Pro rezerwuje obie karty i 24 GiB RAM-u. Zmierz alternatywną syntezę strumieniową z próbką głosu, zanim przyjmiesz, że animator może stale korzystać z jednej karty.
6. Pierwszy eksperyment sprzętowy przeznacza jedną kartę na FlashHead Lite, a drugą na mały model językowy i syntezę. Sprawdź rozpoznawanie na CPU i GPU. Porównaj z konfiguracją jednokartową. Unikaj ponownego ładowania modeli między turami. Porównaj jakość i czas odpowiedzi podczas jednoczesnego generowania obrazu oraz po utracie dostępnego VRAM-u.

## Jak odróżnić rozmowę na żywo od szybkiego renderu

Punktem odniesienia jest odczucie rozmówcy. Poniższe wartości są wstępnymi kryteriami odbioru dla rozgrzanej sesji lokalnej, bez wywołań narzędzi. Raport ma zawierać medianę, p95 i najgorszy przypadek. Osobno zmierzyć zimny start, wczytanie profilu oraz odpowiedzi wymagające wyszukiwania lub długich obliczeń.

| Co mierzymy na urządzeniu użytkownika | Proponowany próg |
| --- | --- |
| Od końca wypowiedzi do pierwszego słyszalnego słowa odpowiedzi, wliczając wykrycie ciszy | mediana do 1,5 s, p95 do 3 s |
| Od wejścia w słowo do ciszy w głośniku | p95 do 250 ms, bez powrotu poprzedniej wypowiedzi |
| Różnica między ruchem ust a mową | p95 do 100 ms, bez narastającego przesunięcia |
| Płynność na ekranie | cel 25 kl./s, profil obniżony co najmniej 20 kl./s w 95% okien pięciosekundowych, bez liczenia duplikatów |
| Stabilność | 30 minut i przynajmniej 50 tur, 10 przerwań, bez błędu pamięci, narastającej kolejki i osieroconych procesów |

Zapisać rozdzielczość, długość bufora, profile, liczbę kart, czasy każdej fazy, pamięć RAM, swap, VRAM na każdej karcie i opóźnienie przy równoległym zadaniu. Wyznaczyć chwilę końca mowy z nagrania kontrolnego. Znaczniki transportu potwierdzić oglądając i odsłuchując materiał z wyraźnymi sylabami. Ocenić podobieństwo głosu i twarzy, naturalność oczu, włosów i szyi, artefakty wokół ust, ciszę, nakładanie się wypowiedzi i zachowanie przy gorszym mikrofonie. Nie deklarować działania w czasie rzeczywistym na podstawie samych klatek na sekundę.

## Spotkania w Teams i Zoom

To kolejny etap po lokalnej rozmowie. Przewidzieć trzy poziomy reprezentowania użytkownika.

1. **Podszept.** Tylko właściciel widzi proponowane odpowiedzi. Sam decyduje, co powie uczestnikom.
2. **Wystąpienie po zatwierdzeniu.** Asystent prezentuje zaakceptowaną wypowiedź jako oznaczony przedstawiciel AI. Właściciel ma podgląd, natychmiastowe wyciszenie i przejęcie rozmowy.
3. **Delegat.** Osobne upoważnienie na konkretne spotkanie określa czas, temat, listę materiałów i dopuszczalne działania. Awatar może np. przedstawić status projektu, zebrać pytania i zapisać ustalenia. Decyzje finansowe, zobowiązania i ujawnienie poufnych danych kieruje do właściciela. Po zakończeniu upoważnienie wygasa i właściciel otrzymuje podsumowanie, o ile włączył zapis.

Na wejściu spotkania ujawnij uczestnikom, że rozmawiają z asystentem AI i kogo reprezentuje. Zachowaj czytelne oznaczenie w nazwie i obrazie przez całą rozmowę. Nie uruchamiaj niewidocznego zastępstwa. Oddziel uprawnienia właściciela od wypowiedzi gości. Obsłuż wywołanie po imieniu, wypowiedzi nakładające się i rezygnację z zabrania głosu, gdy mówi ktoś inny. Domyślnie nie zapisuj spotkania.

Sprawdzić najpierw kontrolowaną pętlę lokalną z wirtualną kamerą, mikrofonem i oddzielnym powrotem audio bez własnego głosu. Osobno ocenić oficjalny mechanizm bota na każdej platformie, zasady administratora organizacji, zgody uczestników, ustawienia przechowywania i możliwość natychmiastowego odłączenia. Wysyłka głosu i obrazu do platformy spotkań opuszcza komputer. Wskaż to przed połączeniem. Testować na umówionym spotkaniu próbnym. Gotowość dla Teams i Zoom potwierdzić oddzielnie.

## Kolejność prac i definicja ukończenia

- [ ] **Pomiar.** Porównać Lite z alternatywą na tym samym portrecie, mowie PL/EN i ciszy. Następnie dołączyć jednocześnie lokalne ASR, model konwersacji i TTS. Opublikować tabelę wyników, warunki sprzętowe i decyzję o domyślnym wariancie. Gdy zabraknie wydajności, wskazać konkretny etap ograniczający rozmowę.
- [ ] **Pierwsza sesja offline.** Ze świeżego konta utworzyć profil, rozpocząć rozmowę, zmienić język, wejść w słowo i zamknąć sesję. Powtórzyć po restarcie i potwierdzić brak ruchu wychodzącego. Brak modelu wyświetla przygotowanie w aplikacji.
- [ ] **Asystent wykonujący zadania.** Sprawdzić odpowiedź opartą na dokumencie ze źródłem, odmowę wyszukiwania, zatwierdzone wyszukiwanie i obraz w tle. Cofnąć dostęp podczas sesji. Zasymulować polecenie ukryte w dokumencie i ręcznie potwierdzić izolację dwóch kont.
- [ ] **Niezawodność.** Sprawdzić uprawnienia, przerwanie, utratę mikrofonu, zamknięcie karty, zerwanie transportu, awarię Runnera i odzyskanie zasobów. Standardowe testy używają atrap. Osobno uruchomić jawne testy sprzętowe i test przeglądarkowy w PL/EN.
- [ ] **Odbiór pierwszej wersji.** Oddać działającą zakładkę, wywołanie z czatu, dokumentację instalacji, pomiary, krótki film demonstracyjny za zgodą właściciela oraz listę potwierdzonych języków i ograniczeń. Oznaczyć niesprawdzone adaptery jako niedostępne.
- [ ] **Osobny cel spotkań.** Po odbiorze lokalnej rozmowy wybrać pierwszy system i tryb reprezentacji. Wdrożenie delegata wymaga osobnego testu poufności i zakresu pełnomocnictwa.
