package com.tibich.chordnotepad.ui.help

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.tibich.chordnotepad.AppGraph
import com.tibich.chordnotepad.R
import com.tibich.chordnotepad.bridge.QuickStartBlock
import com.tibich.chordnotepad.bridge.QuickStartContent
import com.tibich.chordnotepad.bridge.ScreenCommands
import com.tibich.chordnotepad.bridge.SpanKind
import com.tibich.chordnotepad.ui.editor.SpanStyles
import com.tibich.chordnotepad.ui.editor.spanStylesFor
import com.tibich.chordnotepad.ui.icons.AppIcons
import com.tibich.chordnotepad.ui.theme.appColors

/**
 * Help › Quick Start: the tour's pages one at a time (title, paragraphs and
 * read-only example snippets drawn with the editor's colours), Previous/Next,
 * a "Show at startup" checkbox and an X that closes it from any page.
 *
 * @param content The tour from the session, or null while it is being fetched.
 * @param showAtStartup The checkbox state.
 * @param onShowAtStartupChange The user toggled the checkbox.
 * @param onClose Leave the tour (Done, the X or Back), at any page; the
 *   checkbox is already saved.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun QuickStartScreen(
    content: QuickStartContent?,
    showAtStartup: Boolean,
    onShowAtStartupChange: (Boolean) -> Unit,
    onClose: () -> Unit,
) {
    var pageIndex by rememberSaveable { mutableIntStateOf(0) }
    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(stringResource(R.string.quick_start_title)) },
                navigationIcon = {
                    IconButton(onClick = onClose) {
                        Icon(AppIcons.Close, contentDescription = stringResource(R.string.quick_start_close))
                    }
                },
            )
        },
    ) { padding ->
        if (content == null || content.pages.isEmpty()) {
            Box(Modifier.fillMaxSize().padding(padding), contentAlignment = Alignment.Center) {
                CircularProgressIndicator()
            }
            return@Scaffold
        }
        val pager = QuickStartPager(content.pages.size, pageIndex)
        val page = content.pages[pager.current]
        Column(Modifier.fillMaxSize().padding(padding)) {
            Column(
                Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState(), enabled = true)
                    .padding(horizontal = 20.dp, vertical = 12.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(page.title, style = MaterialTheme.typography.headlineSmall)
                for (block in page.blocks) {
                    when (block.kind) {
                        "snippet" -> Snippet(block)
                        "text" -> Text(block.text, style = MaterialTheme.typography.bodyLarge)
                        // "image": the Android tour has none; the desktop's screenshot isn't bundled.
                    }
                }
            }
            HorizontalDivider()
            Row(
                Modifier.fillMaxWidth().toggleable(
                    value = showAtStartup,
                    role = Role.Checkbox,
                    onValueChange = onShowAtStartupChange,
                ).padding(horizontal = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Checkbox(checked = showAtStartup, onCheckedChange = null, modifier = Modifier.padding(12.dp))
                Text(stringResource(R.string.quick_start_show_at_startup))
            }
            // Back, "1 of 7", Next (Done on the last page): each button sits in
            // an equal half of the row's sides, so the counter is in the middle
            // whatever the buttons' widths.
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp).padding(bottom = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(Modifier.weight(1f), contentAlignment = Alignment.CenterStart) {
                    OutlinedButton(onClick = { pageIndex = pager.previous().current }, enabled = !pager.isFirst) {
                        Text(stringResource(R.string.quick_start_previous))
                    }
                }
                Text(
                    stringResource(R.string.quick_start_page_of, pager.current + 1, pager.pageCount),
                    style = MaterialTheme.typography.bodyMedium,
                    modifier = Modifier.padding(horizontal = 8.dp),
                )
                Box(Modifier.weight(1f), contentAlignment = Alignment.CenterEnd) {
                    if (pager.isLast) {
                        Button(onClick = onClose) { Text(stringResource(R.string.quick_start_done)) }
                    } else {
                        Button(onClick = { pageIndex = pager.next().current }) {
                            Text(stringResource(R.string.quick_start_next))
                        }
                    }
                }
            }
        }
    }
}

/**
 * An example song as the editor draws it in the current theme (ChordEditor's
 * background, text and span colours): monospace, chords highlighted, not
 * editable. Lines never wrap (a chord stays over its lyric): the font shrinks
 * so the longest line fits the box ([snippetFontSize]), and below the
 * smallest size the box scrolls sideways.
 */
@Composable
private fun Snippet(block: QuickStartBlock) {
    val colors = appColors
    val measurer = rememberTextMeasurer()
    val density = LocalDensity.current
    Surface(
        shape = RoundedCornerShape(6.dp),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        color = colors.surface,
    ) {
        BoxWithConstraints {
            // One column's width per sp of the monospace font, in pixels.
            val advance = remember(measurer, density) {
                measurer.measure("0", TextStyle(fontFamily = FontFamily.Monospace, fontSize = 100.sp)).size.width / 100f
            }
            val padding = with(density) { 24.dp.toPx() }
            val size = snippetFontSize(block.text, constraints.maxWidth - padding, advance)
            Text(
                remember(block, colors) { snippetText(block, spanStylesFor(colors)) },
                color = colors.editorText,
                fontFamily = FontFamily.Monospace,
                fontSize = size.sp,
                softWrap = false,
                modifier = Modifier.background(colors.surface).horizontalScroll(rememberScrollState()).padding(12.dp),
            )
        }
    }
}

/** The snippet's text with the editor's span styles applied (see [snippetRuns]). */
internal fun snippetText(
    block: QuickStartBlock,
    spanStyles: List<Pair<SpanKind, SpanStyle>> = SpanStyles,
): AnnotatedString {
    val styles = spanStyles.toMap()
    return buildAnnotatedString {
        append(block.text)
        for (run in snippetRuns(block)) {
            styles[run.kind]?.let { addStyle(it, run.start, run.end) }
        }
    }
}

/**
 * Quick Start over the session: fetches the tour (`request_quick_start`),
 * and sends the "Show at startup" checkbox back (`set_show_quick_start_on_startup`).
 */
@Composable
fun QuickStartRoute(graph: AppGraph, onClose: () -> Unit) {
    val commands = remember(graph) { ScreenCommands(graph.pyHost) }
    val content by graph.repository.quickStart.collectAsState()
    val settings by graph.repository.settings.collectAsState()
    LaunchedEffect(commands) { commands.requestQuickStart() }
    // The checkbox follows the setting once the session has echoed a change;
    // until then the tour's own value.
    var show by rememberSaveable { mutableStateOf<Boolean?>(null) }
    QuickStartScreen(
        content = content,
        showAtStartup = show ?: settings?.values?.showQuickStartOnStartup ?: content?.showOnStartup ?: true,
        onShowAtStartupChange = {
            show = it
            commands.setShowQuickStartOnStartup(it)
        },
        onClose = onClose,
    )
}
