# SoulX-FlashHead Lite w rozmowie z awatarem

Pomiar lokalny z 14 grudnia 2026 r. Pierwsze próby odbyły się poza aplikacją. Konfigurację zintegrowanej [rozmowy z awatarem](../avatar-conversations.md) opisuje osobna instrukcja. Użytkownik zaakceptował pobranie wag i warunki Apache 2.0 oraz Open RAIL-M dla dekodera LTX.

## Skąd mechaniczny ruch

Wariant A wybiera co 40 ms gotową klatkę z 24 wariantów ust dla każdej z 60 pozycji głowy. Dzięki temu obraz jest ostry, ale głowa wraca do tej samej pozycji co 2,4 s. Zmiany kształtu warg bywają skokowe. Próba z płynnym sterowaniem LivePortrait na każdej klatce osiągnęła około 9 kl./s.

FlashHead Lite generuje ruch całej twarzy. W próbkach zmieniają się też spojrzenie i pochylenie głowy. Obraz jest trochę bardziej miękki. Porównanie wykorzystuje jeden portret i tę samą ścieżkę głosową w obu kolumnach. Pary mają 164 i 124 klatki. Ostatnią nadmiarową klatkę krótszej wypowiedzi przycięto do długości oryginału. Nie interpolowano ruchu. Ocena naturalności pozostaje subiektywna.

## Pomiar obrazu

Dwie karty RTX 3060 po 12 GiB, 32 GB RAM. Na pojedynczej karcie przetworzono nagranie o Warszawie w porcjach po 24 nowe klatki przy 25 kl./s. Każda porcja zachowuje 9 klatek kontekstu. Model dostaje 8 s historii dźwięku 16 kHz. BF16, ziarno 43, bez FP8 i torch.compile. Wynik to 24 podzielone przez średni czas porcji po pominięciu pierwszej, z obliczeniem reprezentacji dźwięku i synchronicznym kodowaniem JPEG. Ostatnia porcja zawiera dopełnienie. To krótka próba przepustowości.

| Bok obrazu | Kroki | Standardowe wykonanie | Z grafem CUDA |
| --- | ---: | ---: | ---: |
| 384 px | 4 | 32,1 kl./s | — |
| 416 px | 4 | 28,3 kl./s | — |
| 448 px | 4 | 23,3 kl./s | 28,6 kl./s |
| 512 px | 4 | 18,3 kl./s | 24,5 kl./s |
| 448 px | 2 | 32,7 kl./s | — |
| 512 px | 2 | 27,2 kl./s | — |

Wariant z grafem CUDA odtwarza krok odszumiania ze stałymi tensorami i wylicza współczynniki obrotu raz dla wybranego rozmiaru. Zachowuje dekodowanie obrazu, korekcję barw i kodowanie kontekstu. Przy dwóch krokach widać utratę detali. W mniejszych rozdzielczościach usta czasem prawie się nie otwierają.

## Jednoczesna synteza głosu i obrazu

VoxCPM2 na jednej karcie generował mowę z próbki użytkownika, a Lite na drugiej otrzymywał kolejne porcje po 960 ms. Kodowanie JPEG działało asynchronicznie. Pomiar zaczyna się po rozgrzaniu obu modeli, gdy gotowy tekst trafia do syntezy. Kończy się po zakodowaniu pierwszej porcji obrazu. Każda komórka to jedna próba. Tekst angielski i wygenerowany dźwięk były identyczne dla obu rozmiarów. Teksty polskie były różne.

| Bok | PL | EN | Największe spóźnienie następnej porcji względem odtwarzania |
| --- | ---: | ---: | ---: |
| 448 px | 1,57 s | 1,49 s | 0 ms |
| 512 px | 1,80 s | 1,62 s | 3 ms |

Próbki trwały 4,8–5,76 s. Nie mierzono tu czasu rozpoznawania pytania, generowania odpowiedzi, sieci ani bufora przeglądarki. W polskiej próbie 512 px transkrypcja zmieniła dwie końcówki wyrazów. Osobno należy ocenić wymowę.

## Czy da się zwolnić drugą kartę dla modelu językowego?

Na jednej RTX 3060 z Lite 448 px i VoxCPM2 pierwsza próba skończyła się błędem alokacji pamięci przy generowaniu. Po zwolnieniu pamięci podręcznej po rozgrzewce i użyciu rozszerzalnych segmentów alokatora udało się dokończyć obie wypowiedzi. Szczyt w próbkach nvidia-smi wyniósł 11 875 MiB. Alokator nadal raportował nieudane próby przydziału. Dźwięk obu wypowiedzi był bajt w bajt zgodny z próbą na dwóch kartach przy 512 px.

| Język | Do pierwszej porcji | Maksymalne spóźnienie następnej porcji |
| --- | ---: | ---: |
| PL | 2,36 s | 1,58 s |
| EN | 2,13 s | 1,14 s |

Spóźnienie to różnica między gotowością porcji a chwilą, w której powinna zacząć się jej prezentacja przy odtwarzaniu od razu po pierwszej porcji. Tak duży zapas trzeba by dodać do bufora dla tych krótkich wypowiedzi. Przy dłuższych odpowiedziach zaległość może narastać.

## Decyzja

W porównaniu A/B użytkownik zdecydowanie wybrał **B · FlashHead Lite**. To wybór sposobu animacji. Oba rozmiary były dostępne pod literą B. Wariant A (LivePortrait z Wav2ARKit) zostaje punktem odniesienia do oceny ostrości i działającym trybem rozmowy.

### Integracja z GPU · 15 grudnia

Model językowy pozostaje na GPU. Zamiast ładować cały model na jednej karcie, Localune dzieli warstwy przez istniejący mechanizm llama.cpp. Przy rezydentnym modelu Qwen3.5 9B Q6_K z kontekstem 8192 i pamięcią podręczną Q8 telemetria pokazała 3508 i 4630 MiB zajętych na kartach przed uruchomieniem głosu i obrazu. Każda karta obsługuje dodatkowo jeden proces. Głos otrzymuje kartę z większą ilością wolnej pamięci.

W powtórzeniu z identycznym nagraniem po polsku wersja 448 px zbyt słabo poruszała ustami. Przy 512 px wyraźniej widać artykulację. Odtwarzanie wymaga 25 kl./s i ma niewielki zapas. Kodowanie JPEG działa równolegle. Pomiar samej animacji nie wyznacza czasu odpowiedzi w rozmowie.

### Wersje użyte w pomiarze

- [Kod SoulX-FlashHead](https://github.com/Soul-AILab/SoulX-FlashHead/tree/8ca0f753181ec972eb6eff8455638f0878a74317) w niezmienionym katalogu źródłowym. Graf CUDA powstał w osobnym skrypcie.
- [Wagi Lite i LTX](https://huggingface.co/Soul-AILab/SoulX-FlashHead-1_3B/tree/74d81686a7bd750b276ec1ade295bc4077c5868a) i [licencje składników](https://huggingface.co/Soul-AILab/SoulX-FlashHead-1_3B#component-licenses).
- [Enkoder Wav2Vec2](https://huggingface.co/facebook/wav2vec2-base-960h/tree/22aad52d435eb6dbaf354bdad9b0da84ce7d6156) oraz lokalny [profil głosu](../../host-runner/ai_station_runner/recipes/avatar-voice-v1.json).
