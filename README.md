# Aritech ATS1000A-IP voor Home Assistant

Ontwikkelrepository voor een nieuwe Python-driver voor de Aritech Advisor Advanced ATS1000A-IP. Het doel is om vanuit Home Assistant de actuele toestand van een gebied te lezen en dat gebied met een bevoegde paneelgebruiker in of uit te schakelen, rechtstreeks via het lokale netwerk.

## Ontwikkelstatus

De eerste versie bevat de berichtframing, de CRC-controle en het verband tussen gebiedsstatussen en de alarmstatus in Home Assistant. De unittests gebruiken fictieve gegevens. Aanmelden op de centrale en bedieningsopdrachten versturen volgen in een volgende ontwikkelstap. De integratie is in deze fase nog niet installeerbaar via de gebruikersinterface.

## Ontwikkelen

De broncode staat in `custom_components/aritech_ats1000aip/`. Open de repository als werkmap in VS Code en voer vanuit de hoofdmap de tests uit:

```sh
python3 -m unittest discover -s tests -v
```

De tests draaien zonder netwerkverbinding. Bewaar persoonlijke paneelinstellingen, sleutels en pincodes buiten de repository.
