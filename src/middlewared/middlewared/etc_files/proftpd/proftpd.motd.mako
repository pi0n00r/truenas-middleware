## AI-NOTICE:Schema-Version=0.1
## AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
## AI-NOTICE:License=LGPL-3.0-only
## AI-NOTICE:Project=truenas-middleware
## AI-NOTICE:Repository=https://github.com/pi0n00r/truenas-middleware
<%
    ftp = render_ctx['ftp.config']
    if ftp["banner"]:
        banner = ftp["banner"]
    else:
        banner = "Welcome to geNASis FTP Server"

%>\
${banner}
