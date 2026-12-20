## AI-NOTICE:Schema-Version=0.1
## AI-NOTICE:Copyright-Holder=Transcend Spectrum Inc.
## AI-NOTICE:License=LGPL-3.0-only
## AI-NOTICE:Project=geNASis
## AI-NOTICE:Repository=https://github.com/pi0n00r/truenas-middleware
<%
    buildtime = middleware.call_sync('system.build_time')
    motd = middleware.call_sync('system.advanced.config')['motd']
    if motd == 'Welcome to TrueNAS':
        motd = 'Welcome to geNASis'
%>\

    geNASis (c) 2026 Transcend Spectrum Inc.
    Includes software (c) 2009-${buildtime.year} iXsystems, Inc. and other contributors.
    Components are distributed under their respective licences.

    Documentation, help and releases:
    https://github.com/pi0n00r/genasis

Warning: use the geNASis WebUI, CLI or API to change generated configuration.
Direct edits to generated files may be overwritten or cause system failure.

% if motd:
${motd}
% endif
