# Base R renderer of precomputed results. No inferential statistics.
# Arguments are explicitly prepared and validated by aps.py.
a <- commandArgs(trailingOnly=TRUE)
if (length(a) < 18) stop('Invalid arguments')
d <- read.csv(a[1], check.names=FALSE, colClasses='character', stringsAsFactors=FALSE, na.strings=NULL)
kind <- a[3]; w <- as.numeric(a[4]); h <- as.numeric(a[5]); dpi <- as.integer(a[6]); font <- a[7]
label <- as.numeric(a[8]); tick <- as.numeric(a[9]); bg <- a[10]; fg <- a[11]; primary <- a[12]; grid <- a[13]
x <- a[14]; y <- a[15]; xl <- a[16]; yl <- a[17]; ncols <- as.integer(a[18]); cols <- character(0)
if(ncols>0) cols <- a[19:(18+ncols)]
extra <- if(length(a)>18+ncols) a[seq.int(19+ncols,length(a))] else character()

cairo_available <- capabilities('cairo') && nzchar(suppressWarnings(grDevices::grSoftVersion()[["cairo"]]))
if (cairo_available) {
  bitmap_device <- 'cairo'
} else if (identical(Sys.info()[['sysname']], 'Darwin') && capabilities('aqua')) {
  bitmap_device <- 'quartz'
} else {
  stop('This R installation needs Cairo PNG support or the native macOS Quartz device')
}
png(a[2], width=w, height=h, units='in', res=dpi, pointsize=label, type=bitmap_device, bg=bg, family=font)
par(family=font, col=fg, col.axis=fg, col.lab=fg, bg=bg, cex.axis=tick/label, cex.lab=1, mar=c(4.2,4.4,.8,.5), bty='l', las=1)
if(kind=='table') {
  par(mar=c(.2,.2,.2,.2)); plot.new(); plot.window(xlim=c(0,1),ylim=c(0,1))
  nr <- nrow(d)+1; nc <- length(cols); step <- 1/nr
  for (j in seq_len(nc)) {
    xx <- (j-1)/nc+.015
    text(xx,1-step/2,cols[j],adj=c(0,.5),font=2,col=primary)
    for(i in seq_len(nrow(d))) {
      marked <- length(extra)==nrow(d)+1 && cols[j]==extra[1]
      text(xx,1-(i+.5)*step,d[i,cols[j]],adj=c(0,.5),col=if(marked) extra[i+1] else fg,
           font=if(marked) 2 else 1)
    }
  }
  for(i in seq_len(nr)) abline(h=1-i*step,col=grid,lwd=.7)
} else {
  yy <- as.numeric(d[[y]])
  if(kind=='bar') {
    cc <- extra; if(length(cc)!=nrow(d)) cc <- rep(primary,nrow(d))
    barplot(yy,names.arg=d[[x]],col=cc,border=NA,xlab=xl,ylab=yl,cex.names=tick/label)
  } else {
    xx <- as.numeric(d[[x]]); plot(xx,yy,type=if(kind=='line') 'b' else 'p',pch=16,lwd=2,col=primary,xlab=xl,ylab=yl)
  }
}
invisible(dev.off())
