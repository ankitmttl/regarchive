#!/bin/bash
# diag (not for main): OCR a few Nagaland Gazette issues in full, keep every line near "regulatory"/"NERC"
D=probes/_licensees/nagaland_gazette; mkdir -p $D
UA="regscraper (contact@ingroenergy.com)"
for u in \
 https://govtpress.nagaland.gov.in/wp-content/uploads/2026/11/31-October-GB_compressed.pdf \
 https://govtpress.nagaland.gov.in/wp-content/uploads/2026/12/15-December-Gb_compressed.pdf \
; do
  n=$(basename $u .pdf); w=/tmp/ng/$n; mkdir -p $w
  curl -sS -m 300 --retry 3 -A "$UA" "$u" -o $w/f.pdf -w "$n %{http_code} %{size_download}\n" || continue
  pdfinfo $w/f.pdf | grep Pages
  pdftotext -layout $w/f.pdf $w/layer.txt; echo "text layer chars: $(wc -c < $w/layer.txt)"
  cp $w/layer.txt $D/$n.layer.txt
  pdftoppm -r 150 -gray -png $w/f.pdf $w/p
  ls $w/p*.png | OMP_THREAD_LIMIT=1 timeout 540 xargs -P 4 -I{} sh -c 'tesseract {} {}.o -l eng >/dev/null 2>&1'
  echo "ocr pages done: $(ls $w/*.o.txt | wc -l)"
  for p in $(ls $w/p*.png | sort -V); do echo "=== page $(basename $p .png)"; cat $p.o.txt 2>/dev/null; done > $D/$n.ocr.txt
  echo "ocr chars: $(wc -c < $D/$n.ocr.txt)"
  grep -n -i -E "regulatory|nerc|electricity" $D/$n.ocr.txt > $D/$n.hits.txt; wc -l $D/$n.hits.txt
done
