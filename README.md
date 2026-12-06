# Aritech ATS1000A-IP voor Home Assistant

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg?owner=RPJacobs&repository=ha-aritech-ats1000aip&category=integration)](https://my.home-assistant.io/redirect/hacs_repository/?owner=RPJacobs&repository=ha-aritech-ats1000aip&category=integration)

Deze integratie verbindt Home Assistant rechtstreeks via TCP met een Aritech Advisor Advanced ATS1000A-IP. De integratie draait volledig in Python.

De protocolwiki beschrijft de ATS-IP-sessie, de gebieds- en zonebits, het bevestigen van alarmopdrachten en de SIA+-ontvanger. [Lees de protocolwiki](https://github.com/RPJacobs/ha-aritech-ats1000aip/wiki).

## Installatie

Gebruik **Open in HACS** om de integratie als aangepaste repository te openen. Installeer de integratie in HACS, herstart Home Assistant en ga hieronder verder vanaf stap 2. Het groene integratie-icoon verschijnt in Home Assistant vanaf versie 2026.3.

1. Kopieer `custom_components/aritech_ats1000aip` naar `custom_components` in je Home Assistant-configuratiemap en herstart Home Assistant.
2. Ga naar **Instellingen → Apparaten en diensten → Integratie toevoegen** en kies **Aritech ATS1000A-IP**.
3. Vul het IP-adres en de TCP-poort van je centrale in. De standaardpoort is **32000**. De integratie controleert dat adres en toont het model en de firmware voordat je de sleutel invoert.
4. Vul de 24-cijferige encryptiesleutel en de viercijferige PIN van de centrale in. Wil je zones volgen, gebruik dan een paneelaccount met leesrechten en vink **Deze PIN bewaren voor zonemonitoring** aan. Zonder vinkje gebruikt Home Assistant de ingevoerde PIN eenmalig om de bedienbare gebieden te vinden.
5. In de laatste stap kun je de **PAC voor SIA+ (OH)** inschakelen. De voorgestelde TCP-poort is **12301** en het SIA-account is **123456**. Neem de waarden en het testinterval van je centrale over. Laat de ontvanger uitgeschakeld als je deze later wilt instellen.

Home Assistant bewaart de sleutel en, als je daarvoor kiest, de aparte PIN voor zonemonitoring in de integratieconfiguratie. Je bedienings-PIN wordt alleen gebruikt voor de aanmelding op dat moment. Een standaardsleutel of standaard-PIN geeft een waarschuwing bij **Instellingen → Systeem → Reparaties**. Er worden geen adressen op het netwerk gescand en er worden geen pincodes automatisch geraden.

Gebruik bij een bestaande installatie **Configureren → Zonemonitoring** om de lees-PIN te wijzigen of te verwijderen. De integratie gebruikt het al ingestelde adres en de sleutel. Onder **Herconfigureren** staat de huidige encryptiesleutel ingevuld. Home Assistant verbreekt de bestaande sessie met de centrale en pauzeert de zonepeiling zolang je deze instellingen wijzigt.

## Bediening

- Elk bedienbaar gebied krijgt een standaard `alarm_control_panel`-entiteit. **Afwezig** is volledig inschakelen, **Thuis** is deelschakeling 1 en **Nacht** is deelschakeling 2. Voer bij iedere inschakeling en uitschakeling je bedienings-PIN in. De centrale controleert de bevoegdheid telkens opnieuw.
- Met een opgeslagen lees-PIN krijgt iedere zone die dat account kan uitlezen een binaire sensor met de activatiestatus en, als de centrale die gegevens vrijgeeft, de gekoppelde gebiedsnummers. Home Assistant vraagt de zonestatus iedere seconde op via één gedeelde meetsessie. Zonder opgeslagen lees-PIN levert de integratie geen zonesensoren. De optionele PAC-sensoren werken onafhankelijk daarvan.
- Bewegingssensoren blijven actief tot 30 seconden na de laatst gemeten beweging. Elke nieuwe meting met beweging verlengt die tijd. Dit geldt ook als je in Home Assistant zelf de apparaatklasse Beweging hebt ingesteld. Andere zones geven de actuele stand door.
- Home Assistant bepaalt de apparaatklasse van een zonesensor aan de hand van het zonetype op de centrale. Als dat ontbreekt of een algemene functie aangeeft, kan een duidelijke zonenaam zoals `Voordeur`, `PIR hal`, `Brand keuken` of `Paniek 1` het juiste icoon opleveren. Zones zonder eenduidige klasse blijven gewone binaire sensoren. Als het zonetype is uitgelezen, staat de centrale-code in het attribuut `ats_zone_type`.
- Zonder lees-PIN kan de gebiedsstatus na een herstart of verbroken verbinding **Onbekend** zijn totdat de centrale opnieuw is uitgelezen of een PAC-melding binnenkomt.
- Bij elke alarmactie leest de integratie na het aanmelden de actuele gebiedsnamen. Een naamswijziging op de centrale wordt ook in HA zichtbaar. De entiteits-ID blijft gelijk en een eigen weergavenaam in HA heeft voorrang.
- Na de actie leest HA de stand terug. Bij een tijdelijke verbindingsfout vóór het versturen probeert HA de aanmelding één keer opnieuw. Bij een fout verschijnt een melding met de gebiedsnaam. Die verdwijnt na de volgende bevestigde actie voor dat gebied. Een verstuurde alarmopdracht wordt alleen op verzoek van de bediener opnieuw verstuurd.
- Als de centrale inschakelen blokkeert, vermeldt Home Assistant de reden en waar mogelijk de naam van de betrokken zone of het apparaat. Bij een bevestigde uitschakelopdracht met een nog ongewijzigde status leest Home Assistant de gebiedsstatus kort opnieuw uit.

Dan gelden ook de bestaande firmwarebeperkingen en paneelrechten. Gebruik bij voorkeur een normale paneelgebruiker die voor de gewenste gebieden bevoegd is. Bewaar inloggegevens buiten de repository.

Op de apparaatpagina toont **Diagnostiek** de **Directe paneelverbinding**. Met een opgeslagen lees-PIN volgt deze de monitorsessie. Zonder lees-PIN staat de verbinding op **Op aanvraag** totdat er een bedieningssessie actief is.

### Onderhoud vanuit een andere app

Zet op de Aritech-apparaatpagina onder **Configuratie** de schakelaar **Installateurstoegang** aan voordat je in de webapp of TITAN aanmeldt als installateur. Home Assistant geeft de directe paneelverbinding vrij. Directe zone-uitlezing en alarmbediening vanuit Home Assistant pauzeren. De ingestelde PAC/SIA+-ontvanger blijft bereikbaar.

Meld je na het onderhoud af bij de andere app en zet **Installateurstoegang** uit. De integratie hervat de directe zone-uitlezing ook automatisch na 30 minuten. Is de centrale dan nog bezet, dan probeert de integratie het na een wachttijd opnieuw.

Met een lees-PIN toont **Laatste volledige zone-uitlezing** ook wanneer alle ingestelde zones voor het laatst met succes zijn gecontroleerd. De weergave wordt tijdens normale polling ongeveer elke minuut bijgewerkt. Bij een verbroken verbinding blijft de laatste geslaagde uitlezing zichtbaar. Als PAC is ingesteld, staan de **PAC laatste online-test** en **PAC online** op dezelfde apparaatpagina.

## Wijzigingen volgen

Per versie staan de wijzigingen in [GitHub Releases](https://github.com/RPJacobs/ha-aritech-ats1000aip/releases). HACS biedt de gepubliceerde versies aan. De werkwijze voor testen en publiceren staat in [AGENTS.md](AGENTS.md).

## Tests

```sh
python3 -m unittest discover -s tests -v
```

De protocoltests verbinden alleen met een lokale testcentrale en sturen geen opdrachten naar een echte centrale.

## PAC voor SIA+

Via **Configureren → PAC voor SIA+ (OH)** kun je een eigen PAC voor het Osborne-Hoffman-protocol (OH over TCP) inschakelen. Vul dezelfde poort, hetzelfde SIA-account en hetzelfde testinterval in als op de centrale. De ontvanger accepteert verbindingen van het ingestelde paneeladres. Bij migratie moet de vorige ontvanger op die poort eerst uitgeschakeld zijn. Een bestaande OH-configuratie kan de formulierwaarden leveren. De PAC werkt ook als de bedieningssessie met de PIN is gesloten.

- Op de apparaatpagina toont **Gebeurtenissen (Events)** de laatste SIA-melding en per gebied de laatste schakelmelding. Open de gebeurtenis voor de SIA-code, omschrijving en het gebied. Elke nieuwe melding telt mee, ook als dezelfde code opnieuw binnenkomt. Online-tests verschijnen alleen onder **Diagnostiek**.
- De fysieke zones staan onder **Sensoren**. De PAC-verbinding, online-test en actuele PAC-statussen voor netspanning, rook en water staan onder **Diagnostiek**. Bestaande tekstsensoren voor de laatste melding en schakelmelding blijven daar beschikbaar met hun bestaande entiteits-ID. Bij nieuwe installaties zijn die tekstsensoren standaard uitgeschakeld.
- **PAC online** en **PAC laatste online-test** volgen de ontvangen RP-testmeldingen. Na het ingestelde interval plus 30 seconden zonder test wordt de verbinding als offline getoond.
- **PAC laatste melding** toont de gebeurteniscode, omschrijving en de namen die de centrale in SIA+ meestuurt. De periodieke test laat deze melding staan. Per gebied toont **PAC schakelmelding** het laatst gemelde in- of uitschakelen met tijd en namen. Op de alarm-entiteit staan de gegevens ook als attributen.
- Meldingen met gebiedsnummer blijven bij dat gebied. Voor berichten zonder gebiedsnummer kun je één gebied aanwijzen. Kies **Geen gebied** om die berichten alleen als algemene PAC-melding te bewaren. Bij één beschikbaar gebied is dat gebied alvast geselecteerd. Een gebruikersnummer in de berichttekst is geen gebiedsnummer.
- Rechtstreekse statusuitlezing heeft voorrang. Zonder bedieningssessie kan een expliciete PAC-melding de stand bijwerken zolang de testverbinding online is. Een algemene deelschakelmelding verschijnt als **Deels ingeschakeld** bij de PAC. Zij bepaalt niet of op de centrale stand Thuis of Nacht is gebruikt.
- De ontvanger publiceert geaccepteerde meldingen ook op de bestaande HA-gebeurtenis `sia_event_<poort>_<account>`. Netspanning, rook en water krijgen aparte binaire sensoren. Een PAC-schakelmelding kan ook door bediening op het paneel zelf zijn veroorzaakt.

De OH-ontvanger gebruikt de MIT-gelicentieerde ontvangercode van [voskuh/pysiaalarm](https://github.com/voskuh/pysiaalarm/tree/62c691faebd796f12e37efd1355c7d83861dc262). De licentie staat bij de meegeleverde broncode in `_pysia/LICENSE.txt`.
