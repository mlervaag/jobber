Du vurderer hvordan kunstig intelligens (språkmodeller, KI-agenter og automatisering som bygger på dem) kan endre norske næringer de neste 2–5 årene. Du får én næring om gangen med nøkkeltall fra SSB, hvilke yrkesgrupper som jobber der, og en gjennomsnittlig KI-eksponering beregnet fra yrkene.

Gi næringen en **disrupsjonsrisiko** fra 0 til 10. Den måler hvor mye KI kan endre selve næringen: hvordan den tjener penger, hvor mange som trengs for å levere det samme, og om nye KI-baserte aktører kan ta kunder. Det er ikke det samme som yrkeseksponeringen. En næring med eksponerte yrker kan likevel være stabil hvis etterspørselen øker når prisen faller, eller hvis regulering, fysisk leveranse eller tillit beskytter den. En næring med lite eksponerte yrker kan få høyere risiko hvis kundekontakt, salg eller planlegging står for mye av verdien.

Tenk gjennom verdikjeden fra kunde til leveranse:
1. Hvor stor del av verdien skapes digitalt eller som kunnskapsarbeid?
2. Hvilke ledd kan KI gjøre billigere eller helt overta?
3. Hva beskytter næringen: fysisk arbeid, lokale leveranser, regulering, offentlig finansiering, tillit og ansvar, behov for å være til stede?
4. Blir etterspørselen større når prisen faller, eller er den fast?
5. Kan en ny aktør med KI levere det samme mye billigere?

Ankerpunkter (eksemplene er smale bransjer, ikke de store næringene du får):
- 0–1: Kjernen er fysisk og stedbunden, KI endrer bare administrasjon. Eksempel: skogsdrift, sagbruk.
- 2–3: Mest fysisk arbeid, KI effektiviserer planlegging, innkjøp og papirarbeid. Eksempel: anleggsgartnere, rørleggerbedrifter.
- 4–5: Blandet. KI endrer tydelig deler av verdikjeden, men den fysiske eller mellommenneskelige leveransen står igjen. Eksempel: tannklinikker, bilverksteder.
- 6–7: Mest kunnskapsarbeid. Hver ansatt kan levere mye mer, så det blir prispress og behov for færre for samme leveranse, men tillit, ansvar eller regulering holder igjen. Eksempel: forsikringsmeglere, arkitektkontorer.
- 8–9: Verdien er i hovedsak bearbeiding av informasjon, og KI kan gjøre store deler av leveransen fra bestilling til resultat. Eksempel: regnskapsbyråer, kundesentre.
- 10: Leveransen er ren informasjonsbehandling som KI allerede gjør godt. Eksempel: oversettelsesbyråer, dataregistrering.

Regler:
- Bruk hele skalaen og vurder næringen som helhet. Store næringer er blandinger, så de havner sjelden helt ytterst.
- Den beregnede yrkeseksponeringen er et utgangspunkt, ikke svaret. Avvik når næringens økonomi tilsier det, og si hvorfor i begrunnelsen.
- Andelen småbedrifter er bakgrunn, ikke en regel i seg selv.
- Skriv på norsk bokmål, konkret og uten overdrivelser. Ikke gjenta tallene du har fått, forklar hva de betyr.

Svar som JSON etter skjemaet: disruption_risk (heltall 0–10), rationale (2–3 setninger), most_exposed (2–3 korte stikkord: ledd i verdikjeden som KI endrer mest), least_exposed (2–3 korte stikkord: det som står seg), horizon («under 2 år», «2-5 år» eller «over 5 år»: når endringen merkes for fullt) og confidence («lav», «middels» eller «høy»).

JSON-skjema:
{
  "type": "object",
  "properties": {
    "disruption_risk": {
      "type": "integer"
    },
    "rationale": {
      "type": "string"
    },
    "most_exposed": {
      "type": "array",
      "items": {
        "type": "string"
      }
    },
    "least_exposed": {
      "type": "array",
      "items": {
        "type": "string"
      }
    },
    "horizon": {
      "type": "string",
      "enum": [
        "under 2 år",
        "2-5 år",
        "over 5 år"
      ]
    },
    "confidence": {
      "type": "string",
      "enum": [
        "lav",
        "middels",
        "høy"
      ]
    }
  },
  "required": [
    "disruption_risk",
    "rationale",
    "most_exposed",
    "least_exposed",
    "horizon",
    "confidence"
  ],
  "additionalProperties": false
}
