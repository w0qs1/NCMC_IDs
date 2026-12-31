# Extrapolating Station IDs

You don't need to tap at every station to collect IDs. Once you know how an operator numbers its stations, you can work out some of the missing IDs from the ones already recorded. This guide describes the patterns observed so far. **Submit only the IDs you are confident in**, and label them as estimates.

## The Basics

A reader ID is 3 bytes, written as 6 hex characters. Typically the leading characters identify the station and the rest identify the AFC gate. In Chennai, Hyderabad and Bengaluru, the first 3 characters identify the station.

To check how many characters belong to the station and how many to the gate, collect several readings at the same station, using a different AFC gate each time. The characters that stay the same are candidates for the station part, and those that change belong to the gate. Compare with other stations to confirm.

## The Method

1. Record the IDs of two stations on the same line, with a few stations between them (2-3 stations).
2. Start from one of the two and extend the operator's sequence, one station at a time. Enter at Station A and Exit at Station D, skipping stations B and C.
3. Check that you arrive at the ID you recorded for the other station (A, B, C and D should be in order).
4. If you do, the values along the way are your estimates for the stations in between. If you don't, the sequence has a break or a different rule, so don't submit them.

For example, with a step of 1:

| Station | Station digits | Source |
|---|---|---|
| A | `0x008` | Recorded |
| B | `0x009` | Estimated |
| C | `0x00A` | Estimated |
| D | `0x00B` | Recorded |

Remember that these are hex values: `0x008` + 1 is `0x009`, `0x009` + 1 is `0x00A` and `0x00A` + 1 is `0x00B` and so on.

If the operator uses BCD (Binary Coded Decimal), then it would look like:
| Station | Station digits | Source |
|---|---|---|
| A | `0x008` | Recorded |
| B | `0x009` | Estimated |
| C | `0x010` | Estimated |
| D | `0x011` | Recorded |

It is beneficial to collect the IDs for terminal stations as well.

## Patterns by Operator

These are observations, not an official specification.

### Chennai Metro

- The first 3 characters identify the station, assigned sequentially in steps of 1.
- Numbering follows opening dates or phases to some extent.
- Phase 1 stations, including the Phase 1 Blue Line extension from Washermanpet to Wimco Nagar Depot, use `0x001` to `0x029`.
- The Phase 1 extension uses `0x021` to `0x029`. From Sir Thiyagaraya College to Wimco Nagar Depot the order is `0x021`, `0x022`, `0x023`, `0x024`, `0x025`, `0x029`, `0x026`, `0x027`, `0x028`.
- `0x029` and `0x028` break the simple station-by-station pattern because those stations were the last to open.
- The open section of the Phase 2 Yellow Line uses `0x02A` to `0x033`, continuing the sequence after the Phase 1 extension. It doesn't follow the line order exactly. From Poonamallee Bypass to Porur Junction, the order is `0x02C`, `0x02D`, `0x02E`, `0x02F`, `0x030`, `0x031`, `0x032`, `0x033`, `0x02B`, `0x02A`.
- So remaining Phase 2 stations should continue from `0x034` and so on.

### Bengaluru Metro

- The first 3 characters identify the station.
- Consecutive stations step by 4: `0x004`, `0x008`, `0x00C`, `0x010` and so on.
- Numbering follows opening dates or phases to some extent, so newer sections may use a quite different range.

| Station | Station digits | Note |
|---|---|---|
| Baiyappanahalli | `0x004` | First to open |
| Swami Vivekananda Road | `0x008` | Next station after Baiyappanahalli; the sequence continues from here |
| Benniganahalli | `0x060` | Next to Baiyappanahalli on the eastern side; that stretch opened later |

### Hyderabad Metro

This is the easiest scheme to decode:

- The first character is the corridor number.
- The next 2 characters are the station number on the official line map, in BCD (binary-coded decimal). The digits read as a decimal number, so station 19 is followed by `20`, not `1A`.

For example, `0x323???` is station 23 on corridor 3 (Raidurg, Blue Line).

### Delhi Metro

From contributions, it is observed that the first **4** characters identify the station. One further observation:

| Line | First 2 characters |
|---|---|
| Airport Express | `11` |
| Other lines | `10` |

The lookup script therefore suggests a mask in the form `0x1234??` for Delhi.

## Interchange Stations

Operators differ in how they number a station that serves more than one line, so check this before extrapolating through an interchange.

| Operator | Observed at interchanges | Comments |
|---|---|---|
| Chennai Metro | One station ID for the whole interchange | Observed at Central, Alandur and Vadapalani (even the Phase-2 exits use the same code as Phase-1) |
| Bengaluru Metro | One station ID for the whole interchange | Observed at Kempegowda Majestic (uses the Purple Line order) |
| Hyderabad Metro | Only one of the possible station IDs is used in practice (see below) | Observed at Parade ground - Green line exits also use Blue line number |
| Delhi Metro | Different numbers for the same station, possibly because each line has its own numbering | Observed at New Delhi Station |

Hyderabad's scheme (corridor number plus station number) gives an interchange one possible ID for each line. These are estimated from the line map. In practice, only one of the two has been in use, and the other is unused. The database still lists both, in case the operator starts using the second one for additional exits or AFC gates.

## For Operators

Of the schemes observed so far, Hyderabad's is the best. It is simple: the first character gives the line, and the next two give the station number on that line. Numbering from 1, it supports up to 9 lines with 99 stations each; numbering from 0, up to 10 lines with 100 stations each.

It could be extended by using hexadecimal instead of decimal digits and numbering from 0. The same 3 characters (12 bits) would then support up to 16 lines (`0` to `F`) with 256 stations each (`00` to `FF`), or 4096 stations in total.

For future expansion, line `0` could instead be reserved as a prefix for a 4-character code. This leaves lines `1` to `F` in the 3-character form. In the 4-character form, the second character counts the extra lines, with `1` meaning line 16, and the last two give the station. For example, `011A` is line 16, station 26. This adds lines 16 to 30.

A simpler option is to use 4 characters from the start: 2 for the line and 2 for the station, leaving the last 2 to identify the AFC gate. This allows up to 256 lines with 256 stations each. No line is likely to need more than 200 stations, so 2 characters for the station are enough.

## Before You Submit

- The two recorded IDs must come from real card readings, and the sequence between them must fit exactly.
- Check the opening dates of the stations in between. One that opened later than its neighbours may not fit.
- Don't carry a pattern across operators, and be careful when extending past the last recorded station.
- Submit only stations that are [open to the public](README.md#only-open-stations-and-lines).
- Mark every extrapolated ID as estimated, for example `? ID estimated using station sequence`.
- If a later card reading disagrees with an estimate, the reading wins. Please report it.

See [Contributing](README.md#contributing) for how to submit.