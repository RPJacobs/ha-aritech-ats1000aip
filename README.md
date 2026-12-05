# Aritech ATS1000A-IP voor Home Assistant

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg?owner=RPJacobs&repository=ha-aritech-ats1000aip&category=integration)](https://my.home-assistant.io/redirect/hacs_repository/?owner=RPJacobs&repository=ha-aritech-ats1000aip&category=integration)

Deze integratie verbindt Home Assistant rechtstreeks via TCP met een Aritech Advisor Advanced ATS1000A-IP. De integratie draait volledig in Python, zonder PHP, aparte webapp of sessieserver.

De protocolwiki beschrijft de ATS-IP-sessie, de gebieds- en zonebits, het bevestigen van alarmopdrachten en de SIA+-ontvanger. [Lees de protocolwiki](https://github.com/RPJacobs/ha-aritech-ats1000aip/wiki).

## Installatie

Gebruik **Open in HACS** om de integratie als aangepaste repository te openen. Installeer de integratie in HACS, herstart Home Assistant en ga hieronder verder vanaf stap 2. Het groene integratie-icoon verschijnt in Home Assistant vanaf versie 2026.3.

1. Kopieer `custom_components/aritech_ats1000aip` naar `custom_components` in je Home Assistant-configuratiemap en herstart Home Assistant.
2. Ga naar **Instellingen → Apparaten en diensten → Integratie toevoegen** en kies **Aritech ATS1000A-IP**.
3. Vul het IP-adres en de TCP-poort van je centrale in. De standaardpoort is **32000**. De integratie controleert dat adres en toont het model en de firmware voordat je de sleutel invoert.
4. Vul de 24-cijferige encryptiesleutel en de viercijferige PIN van een bevoegd paneelaccount in.

De sleutel wordt in de configuratie van Home Assistant bewaard. De PIN wordt alleen tijdens het aanmelden gebruikt en wordt niet opgeslagen. Als je een standaardsleutel of standaard-PIN invoert, verschijnt een waarschuwing bij **Instellingen → Systeem → Reparaties**. Er worden geen adressen op het netwerk gescand en er worden geen pincodes automatisch geprobeerd.

## Bediening

- Elk bedienbaar gebied krijgt een standaard `alarm_control_panel`-entiteit. **Afwezig** is volledig inschakelen, **Thuis** is deelschakeling 1 en **Nacht** is deelschakeling 2. De centrale controleert de bevoegdheid opnieuw bij elke opdracht.
- Zones die gekoppeld zijn aan deze gebieden krijgen een binaire sensor met de actuele activatiestatus en de gekoppelde gebiedsnummers. Schakelen gebeurt per gebied. De integratie overbrugt geen afzonderlijke zones.
- Na een herstart of verbroken verbinding toont het gebied **Onbekend**. Open de alarm-entiteit, kies de gewenste stand en voer de PIN in om opnieuw te verbinden en de actie uit te voeren. Via **Herconfigureren** kun je ook alleen de meetsessie herstellen.
- Bij elke alarmactie leest de integratie na het aanmelden de actuele gebiedsnamen. Een naamswijziging op de centrale wordt ook in HA zichtbaar. De entiteits-ID blijft gelijk en een eigen weergavenaam in HA heeft voorrang.
- Na de actie leest HA de stand terug. Bij een fout verschijnt een melding onder **Meldingen**. Die verdwijnt na de volgende bevestigde actie voor dat gebied. Een alarmopdracht wordt alleen op verzoek van de bediener opnieuw verstuurd.

Dan gelden ook de bestaande firmwarebeperkingen en paneelrechten. Gebruik bij voorkeur een normale paneelgebruiker die voor de gewenste gebieden bevoegd is. Bewaar inloggegevens buiten de repository.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

De protocoltests verbinden alleen met een lokale testcentrale en sturen geen opdrachten naar een echte centrale.

## PAC voor SIA+

Via **Configureren** op de Aritech-integratie kun je een eigen PAC voor het Osborne-Hoffman-protocol (OH over TCP) inschakelen. Vul dezelfde poort, hetzelfde SIA-account en hetzelfde testinterval in als op de centrale. De ontvanger accepteert verbindingen van het ingestelde paneeladres. Bij migratie moet de vorige ontvanger op die poort eerst uitgeschakeld zijn. Een bestaande OH-configuratie kan de formulierwaarden leveren. De PAC werkt ook als de bedieningssessie met de PIN is gesloten.

- **PAC online** en **PAC laatste online-test** volgen de ontvangen RP-testmeldingen. Na het ingestelde interval plus 30 seconden zonder test wordt de verbinding als offline getoond.
- **PAC laatste melding** toont de gebeurteniscode, omschrijving en de namen die de centrale in SIA+ meestuurt. De periodieke test laat deze melding staan. Per gebied toont **PAC schakelmelding** het laatst gemelde in- of uitschakelen met tijd en namen. Op de alarm-entiteit staan de gegevens ook als attributen.
- Meldingen met gebiedsnummer blijven bij dat gebied. Voor berichten zonder gebiedsnummer kun je in de opties één gebied aanwijzen. Een gebruikersnummer in de berichttekst is geen gebiedsnummer.
- Rechtstreekse statusuitlezing heeft voorrang. Zonder bedieningssessie kan een expliciete PAC-melding de stand bijwerken zolang de testverbinding online is. Een algemene deelschakelmelding verschijnt als **Deels ingeschakeld** bij de PAC. Zij bepaalt niet of op de centrale stand Thuis of Nacht is gebruikt.
- De ontvanger publiceert geaccepteerde meldingen ook op de bestaande HA-gebeurtenis `sia_event_<poort>_<account>`. Netspanning, rook en water krijgen aparte binaire sensoren. Een PAC-schakelmelding kan ook door bediening op het paneel zelf zijn veroorzaakt.

De OH-ontvanger gebruikt de MIT-gelicentieerde ontvangercode van [voskuh/pysiaalarm](https://github.com/voskuh/pysiaalarm/tree/62c691faebd796f12e37efd1355c7d83861dc262). De licentie staat bij de meegeleverde broncode in `_pysia/LICENSE.txt`.
